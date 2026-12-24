"""Paired browser -> invited role -> private reading -> visible receipt -> one question."""

import asyncio
import json
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.requests import HTTPConnection

from main_logic.role_runtime import expression, resources, runtime
from main_logic.watch_together import caption_reader
from main_routers import browser_viewing as browser
from main_routers.browser_pairing import Pairing
from main_routers import shared_state, terminal_control
from tests.support.loop_waits import wait_until
from utils.host_origin_guard import HostOriginGuardMiddleware

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
_ID = "b" * 32
_START = {"kind": "start", "captions": True, "analysis": True}
_REPLY = "加班倒挺守时的。"
_LINES = ("谁说这回绝不加班？", "结果又是凌晨两点。")
_QUOTES = ("绝不加班", "凌晨两点")


def scope(*, path="/ws/companion/visible", origin=f"chrome-extension://{_ID}"):
    return dict(type="websocket", path=path, scheme="ws", server=("127.0.0.1", 48911),
                client=("127.0.0.1", 1234), query_string=b"",
                headers=[(b"host", b"127.0.0.1:48911"), (b"origin", origin.encode())])


def say(owner, text):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, text, "text")


def _local_browser_environment(monkeypatch):
    # Called explicitly so that imported desk fixtures also get a local profile.
    for flag in ("NEKO_BEHIND_PROXY", "NEKO_ACTIVITY_TRACKER_REMOTE", "ACTIVITY_TRACKER_REMOTE"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_BROWSER_VIEWING", "1")
    monkeypatch.setenv("NEKO_BROWSER_CAPTION_LIMIT", "360")
    monkeypatch.setenv("NEKO_BROWSER_COMPANION_EXTENSION_ID", _ID)


@pytest.fixture
def desk(monkeypatch, request, tmp_path):
    _local_browser_environment(monkeypatch)
    terminal_control.reset_for_tests()
    managers = {}
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: managers)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())

    def create(name):
        controller = HTTPConnection(scope(path=f"/ws/{name}", origin="http://127.0.0.1:48911"))
        manager = managers[name] = SimpleNamespace(
            lanlan_name=name, websocket=controller, session=SimpleNamespace(),
            character_basic_config={name: {"_reserved": {"character_uid": uuid.uuid4().hex}}},
            _can_release_proactive=lambda: True, user_language="zh-CN", _user_language_explicit=True,
            _config_manager=SimpleNamespace(aget_model_api_config=AsyncMock(return_value={"model": "stub"})),
        )
        if getattr(request, "param", None) == "asr" and name == "Alice":
            from tests.support.asr_fakes import _Runtime
            from tests.support.core_asr_harness import _install_ready_lifecycle

            voice = _Runtime()
            _install_ready_lifecycle(voice)
            for key, value in vars(manager).items():
                if key != "session":
                    setattr(voice, key, value)
            manager = managers[name] = voice
        terminal_control.admit(name, controller, uuid.uuid4(), session_id_map={}, session_manager=managers)
        return runtime.get_runtime(manager)

    alice, bob = create("Alice"), create("Bob")
    # Business cases begin after pairing. Persistence and the two-way
    # exchange have separate tests with their own temporary state.
    host = browser.BrowserHost(state_dir=tmp_path / "desk", pair=paired)
    host._book._paired = Pairing(_ID, bytes(32))
    yield alice, bob, host
    alice.revoke()
    bob.revoke()
    terminal_control.reset_for_tests()


async def paired(socket, _key):
    return socket


class Socket:
    def __init__(self):
        self.scope = scope()
        self.inbox = asyncio.Queue()
        self.outbox = asyncio.Queue()
        self.close = AsyncMock()
        self.accept = AsyncMock()
        self.seq = 0

    async def receive_text(self):
        return json.dumps(await self.inbox.get())

    async def send_json(self, body):
        self.outbox.put_nowait(body)

    async def next(self, kind):
        body = await asyncio.wait_for(self.outbox.get(), 2)
        assert body["kind"] == kind
        return body

    async def preview(self, host):
        task = asyncio.create_task(host.serve(self))
        offer = await self.next("preview")
        assert set(offer) == {"kind", "invitation", "role", "expiresIn"}
        assert 0 < offer["expiresIn"] <= 60000
        return task, offer

    def confirm(self, offer, **options):
        self.inbox.put_nowait({**_START, "invitation": offer["invitation"], **options})

    async def start(self, host):
        task, offer = await self.preview(host)
        self.confirm(offer)
        await self.next("ready")
        return task

    def frame(self, position, cue=None, kind="frame", rate=1):
        self.seq += 1
        self.inbox.put_nowait(dict(kind=kind, seq=self.seq, position=position, rate=rate,
                                   cue=cue, at=time.time_ns() // 1_000_000))

    def shown(self, seq, phase, **fields):
        self.inbox.put_nowait(dict(kind="shown", seq=seq, phase=phase, at=time.time_ns() // 1_000_000, **fields))


async def test_local_pair_is_limited_to_the_explicit_caption_endpoint(desk, monkeypatch):
    app = AsyncMock()
    guard = HostOriginGuardMiddleware(app, paired_extension=browser.paired_caption_extension)
    await guard(scope(), AsyncMock(), AsyncMock())
    app.assert_awaited_once()
    app.reset_mock()
    for data in [scope(path="/ws/Alice"), scope(origin=f"chrome-extension://{'a' * 32}"),
                 {**scope(), "query_string": b"x"}, {**scope(), "client": ("192.0.2.1", 49152)}]:
        await guard(data, AsyncMock(), AsyncMock())
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    await guard(scope(), AsyncMock(), AsyncMock())
    app.assert_not_awaited()


@pytest.mark.parametrize("reason", ["no_invite", "game", "two", "expired", "quiet", "reconnect", "closing",
                                    "changed_role", "not_enabled", "no_budget", "no_analysis"])
async def test_selection_requires_a_single_live_invitation(desk, reason, monkeypatch):
    alice, bob, host = desk
    if reason != "no_invite":
        say(alice, "/neko game together" if reason == "game" else "/neko watch")
    if reason == "two":
        say(bob, "陪我看视频吧")
    if reason == "expired":
        alice.component("viewing").invitation.expires = 0
    if reason == "quiet":
        alice.component("work").control("quiet", True)
    if reason == "reconnect":
        alice.manager.session = SimpleNamespace()
    if reason == "closing":
        terminal_control.current_viewing_controller(alice.manager).closing = True
    if reason == "changed_role":
        alice.revoke()
    if reason == "not_enabled":
        monkeypatch.delenv("NEKO_BROWSER_VIEWING")
    if reason == "no_budget":
        monkeypatch.setenv("NEKO_BROWSER_CAPTION_LIMIT", "0")
    sock = Socket()
    if reason == "no_analysis":
        task, offer = await sock.preview(host)
        sock.confirm(offer, analysis=False)
        await task
        assert alice.component("viewing").invitation is not None
    else:
        await host.serve(sock)
    if reason != "not_enabled":
        assert await sock.next("reselect") == {"kind": "reselect"}
    assert sock.outbox.empty() and host.active is None
    alice.manager._config_manager.aget_model_api_config.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["pending", "expired", "declined", "no_model", "send_timeout",
                                     "ready", "idle", "invalid", "playing"])
async def test_only_an_observed_browser_player_replaces_the_builtin_video(desk, outcome):
    alice, _, host = desk
    view = alice.component("viewing")
    view.selected("movie")
    view.record("movie", "play", 10, time.monotonic())
    say(alice, "陪我看视频吧")
    sock = Socket()
    if outcome in {"ready", "idle", "invalid", "playing"}:
        task = await sock.start(host)
        if outcome == "idle":
            sock.inbox.put_nowait({"kind": "idle"})
        elif outcome in {"invalid", "playing"}:
            sock.frame(-1 if outcome == "invalid" else 0, kind="resume")
        sock.inbox.put_nowait({"kind": "revoke"})
        await task
    elif outcome != "pending":
        task, offer = await sock.preview(host)
        if outcome == "expired":
            view.invitation.expires = 0
        if outcome == "no_model":
            alice.manager._config_manager.aget_model_api_config.return_value = {}
        if outcome == "send_timeout":
            sock.send_json = AsyncMock(side_effect=TimeoutError)
        sock.confirm(offer, analysis=outcome != "declined")
        await task
        if outcome in {"expired", "declined"}:
            await sock.next("reselect")
        assert sock.outbox.empty()

    # A successful handoff also rejects late reports from the old video.
    view.record("movie", "progress", 17, time.monotonic())
    read = say(alice, "看到哪了？")
    if outcome == "playing":
        assert not read or "last_reported_video_position_s" not in (read() or "")
    else:
        assert read and json.loads(read())["character_activity"]["last_reported_video_position_s"] == 17


async def test_delayed_mount_forwarding_does_not_shorten_a_real_reading(monkeypatch):
    # Sent at 0, displayed at 10 ms, mount delivered at 90 ms, readable at 415 ms.
    view = object.__new__(browser.Viewing)
    item = SimpleNamespace(line="一")
    view.pending = (1, item, 0.0)
    view.player = SimpleNamespace(receipt=lambda _: True, still_welcome=lambda: True)
    view.last_stamp = 0
    view.budget = SimpleNamespace(readable=0)
    view._remember = lambda window: None
    view._retract = lambda: None
    monkeypatch.setattr(browser, "reading_ms", lambda _: 360)
    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: 0.09, time_ns=lambda: 90_000_000))
    await view._receipt({"kind": "shown", "seq": 1, "phase": "mounted"}, 1, 10)
    assert not view._reading.confirms(310, 300, 0.415)
    assert not view._reading.confirms(410, 400, 0.215)
    assert not view._reading.confirms(410, 400, 1.1)
    assert view._reading.confirms(410, 400, 0.415)


@pytest.mark.parametrize("outcome", ["failure", "abstain", "invalid", "malformed", "unplayed"])
async def test_spent_review_has_one_outcome(desk, monkeypatch, outcome):
    alice, _, host = desk
    llm = client(monkeypatch, (_QUOTES[0], "凌晨三点") if outcome == "unplayed" else _QUOTES)
    if outcome == "failure":
        llm.ainvoke.side_effect = RuntimeError("synthetic service error")
    elif outcome != "unplayed":
        llm.ainvoke.return_value.content = {"abstain": "{}", "invalid": '{"line":"hi"}', "malformed": "!"}[outcome]
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        pair(sock)
        await until(lambda: host.budget.attempts and not host.budget._busy)
        b = host.budget
        assert (b.failed, b.abstained, b.rejected, b.malformed) == (
            outcome == "failure", outcome == "abstain", outcome in ("invalid", "unplayed"), outcome == "malformed",
        )
        assert b.attempts == 1 and sock.outbox.empty()
        llm.ainvoke.assert_awaited_once()
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task


@pytest.mark.parametrize("event", ["ended", "exit"])
@pytest.mark.parametrize("stage", ["invited", "ready", "playing"])
async def test_old_builtin_video_ending_only_retires_its_own_source(desk, event, stage):
    alice, _, host = desk
    view = alice.component("viewing")
    view.selected("old")
    view.record("old", "play", 10, time.monotonic())
    say(alice, "/neko watch")
    sock = Socket()
    if stage == "invited":
        view.record("old", event, 12, time.monotonic())
        assert view.invitation is not None
    task = await sock.start(host)
    try:
        if stage == "ready":
            view.record("old", event, 12, time.monotonic())
            assert view.browser is host.active and not task.done()
        sock.frame(0, kind="resume")
        await until(lambda: host.active and not host.active.paused)
        if stage == "playing":
            view.record("old", event, 12, time.monotonic())
        assert host.active.current()
        view.record("old", "progress", 13, time.monotonic())
        read = say(alice, "看到哪了？")
        assert not read or "last_reported_video_position_s" not in (read() or "")
        # A real new selection still replaces the browser.
        view.selected("another")
        assert view.browser is None
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task


@pytest.mark.parametrize("order", ["invited", "ready", "playing", "finished", "legacy", "builtin_last", "other_role"])
async def test_builtin_pick_finishing_late_respects_newer_browser_choice(desk, monkeypatch, tmp_path, order):
    from threading import Event

    from fastapi import HTTPException

    from main_logic.watch_together.library import Library
    from main_routers import watch_together_router as scene

    alice, bob, host = desk
    builtin = bob if order == "other_role" else alice
    route = {"game_route_active": True}
    started, release = Event(), Event()
    library = Library(tmp_path / "library")

    def wait_for_manifest(*args):
        started.set()
        assert release.wait(5)
        return {}

    async def watch(**body):
        data = {"lanlan_name": builtin.manager.lanlan_name, **body}
        return await scene.watch(SimpleNamespace(headers={}, json=AsyncMock(return_value=data)))

    monkeypatch.setattr(scene, "_active_scene_state", lambda _: route)
    monkeypatch.setattr(scene, "application_library", lambda: library)
    monkeypatch.setattr(library, "manifest", wait_for_manifest)
    sock = Socket()
    remote = None
    pick = None
    payload = {"action": "start", "job": "job", "version": "v"}
    if order != "legacy":
        payload["report_superseded"] = True
    try:
        if order != "builtin_last":
            pick = asyncio.create_task(watch(**payload))
            await until(started.is_set)
        say(alice, "/neko watch")
        if order != "invited":
            remote = await sock.start(host)
            if order != "ready":
                sock.frame(0, kind="resume")
                await until(lambda: host.active and not host.active.paused)
            if order in ("finished", "legacy"):
                sock.inbox.put_nowait({"kind": "revoke"})
                await remote
        if order == "builtin_last":
            pick = asyncio.create_task(watch(**payload))
            await until(started.is_set)

        release.set()
        superseded = order in ("playing", "finished", "legacy")
        if order == "legacy":
            with pytest.raises(HTTPException) as err:
                await pick
            assert err.value.status_code == 409
            pick = None
        else:
            result = await pick
        row, = library.watches()
        original = row["id"]
        if order != "legacy":
            assert result == ({"status": "superseded"} if superseded else {"id": original})
        if superseded:
            assert "watch_together_id" not in route
            with pytest.raises(HTTPException) as err:
                await watch(id=original, position=17, event={"type": "progress"})
            assert err.value.status_code == 409
            assert not library.watch_brief(original)["played"]
            assert library.watch_brief(original)["progress"] is None
        else:
            assert route["watch_together_id"] == original
            assert await watch(id=original, position=17, event={"type": "progress"}) == {"ok": True}
        if order == "invited":
            assert alice.component("viewing").invitation is not None
            remote = await sock.start(host)
        if order in ("finished", "legacy", "builtin_last"):
            assert alice.component("viewing").browser is None
        else:
            assert host.active is not None and host.active.current()
        read = say(builtin, "看到哪了？")
        if superseded:
            assert not read or "last_reported_video_position_s" not in (read() or "")
            # A fresh user click still starts the same film and reports its own progress.
            again = (await watch(**payload))["id"]
            assert original != again
            assert await watch(id=again, position=17, event={"type": "progress"}) == {"ok": True}
            assert library.watch_brief(again)["played"] and not library.watch_brief(original)["played"]
            read = say(builtin, "看到哪了？")
        assert json.loads(read())["character_activity"]["last_reported_video_position_s"] == 17
    finally:
        release.set()
        sock.inbox.put_nowait({"kind": "revoke"})
        await asyncio.gather(*(task for task in (pick, remote) if task is not None))


def pair(sock, lines=_LINES):
    sock.frame(0, dict(key="one", start=0, end=0.1, text=lines[0]), "resume")
    sock.frame(0.1, dict(key="two", start=0.1, end=0.25, text=lines[1]))


def client(monkeypatch, quotes=_QUOTES):
    response = SimpleNamespace(
        content=json.dumps({"setup": 0, "earlier": quotes[0], "now": quotes[1], "line": _REPLY}),
        response_metadata={"finish_reason": "stop"}, usage={"prompt_tokens": 23, "completion_tokens": 8},
    )
    llm = SimpleNamespace(ainvoke=AsyncMock(return_value=response), aclose=AsyncMock())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=llm))
    return llm


async def until(check):
    await wait_until(check, 3)


@pytest.mark.parametrize("lines,quotes,at_end", [
    (_LINES, _QUOTES, False),
    # A complete exchange with no shared terms can yield a reaction in the viewer's language.
    (("I'll leave by six.", "The clock reads two past midnight."), ("leave by six", "past midnight"), False),
    (("今晚还加班吗？", "嗯。"), ("加班", "嗯"), True),
])
async def test_only_the_readable_line_reaches_its_next_question(desk, monkeypatch, lines, quotes, at_end):
    alice, bob, host = desk
    llm = client(monkeypatch, quotes)
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        pair(sock, lines)
        if at_end:
            # This observation confirms the single-character answer and
            # starts a review. Delivery still needs a fresh playback update.
            sock.frame(0.25)
        await until(lambda: not host.budget._busy and host.budget.attempts)
        assert host.budget.prepared == 1 and sock.outbox.empty()
        sock.frame(0.26)
        message = await sock.next("line")
        assert message["line"] == _REPLY
        assert host.active.branch.read() is None
        sock.shown(message["seq"], "mounted")
        await until(lambda: host.budget.presented)
        assert host.active.branch.read() is None
        await asyncio.sleep(0.36)
        sock.frame(0.6)
        sock.shown(message["seq"], "readable", played=360)
        await until(lambda: host.budget.readable)
        assert host.budget.followup_ready == 1
        other = say(bob, "为什么这么说？")
        assert not other or _REPLY not in (other() or "")
        answer = say(alice, "你刚才为什么这么说？")
        assert answer and json.loads(answer())["character_activity"] == {
            "last_displayed_video_quip": _REPLY, "scope": "personal_reaction_only", "plot_evidence": "unavailable",
        }
        after = say(alice, "你刚才为什么这么说？")
        assert not answer() and (not after or _REPLY not in (after() or ""))
        stats = resources.inference_budget.snapshot()["caption_review"]
        assert stats["attempts"] == stats["usage_reports"] == 1
        assert stats["input_tokens"] == 23 and stats["active"] == 0
        llm.ainvoke.assert_awaited_once()
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task
    assert host.active is None and alice.component("viewing").browser is None
    assert alice.component("viewing").invitation is None


@pytest.mark.parametrize("reason", ["pause", "jump", "replace", "turn", "close", "mode"])
async def test_a_slow_reader_cannot_outlive_the_player_or_turn(desk, monkeypatch, reason):
    alice, _, host = desk
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def review(**kwargs):
        assert kwargs["before_request"]()
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(caption_reader, "review", review)
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        pair(sock)
        await asyncio.wait_for(entered.wait(), 1)
        if reason == "pause":
            sock.frame(0, kind="pause")
        elif reason == "jump":
            sock.frame(30, kind="resume")
        elif reason == "replace":
            sock.frame(0.13, dict(key="two", start=0.1, end=0.25, text="说错了。"))
        elif reason == "turn":
            say(alice, "别接话")
        elif reason == "mode":
            say(alice, "/neko work")
        else:
            sock.inbox.put_nowait({"kind": "revoke"})
        await asyncio.wait_for(cancelled.wait(), 1)
        await until(lambda: not host.budget._busy)
        assert resources.inference_budget.snapshot()["caption_review"]["active"] == 0
        assert sock.outbox.empty() and host.budget.presented == 0
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task


@pytest.mark.parametrize("desk", ["asr"], indirect=True)
@pytest.mark.parametrize("other_speech", ["none", "before", "inside", "between", "after", "changed_session", "expired"])
async def test_independent_asr_owns_only_its_own_speech_rotation(desk, other_speech):
    from main_logic.core.turn import TurnMixin
    from main_logic.voice_turn.contracts import VoiceTranscriptEvent
    from tests.unit.test_turn_context_request_view import _context

    alice, _, host = desk
    manager = alice.manager
    manager.current_speech_id = "at-display"
    manager._takeover_active = False
    manager.lock = asyncio.Lock()
    manager.state = SimpleNamespace(mark_user_input_preempt=Mock(), fire=AsyncMock())
    manager.audio_resampler = Mock()
    manager.send_user_activity = AsyncMock()
    manager._clear_tts_pipeline = AsyncMock()
    if other_speech == "inside":
        manager.send_user_activity.side_effect = lambda: setattr(manager, "current_speech_id", "other")
    manager._reset_ai_turn_buffer = Mock()
    manager.handle_new_message = TurnMixin.handle_new_message.__get__(manager)
    session = manager.session
    session.resident_turn_context_ids = list
    session.submit_external_voice_turn = AsyncMock()
    manager._start_turn_context = Mock(return_value=None)

    async def collect(*args, **kwargs):
        await asyncio.sleep(0)
        return _context()

    async def accept(text, **kwargs):
        expression.capture_voice_input(
            manager, on_role_advice=kwargs["on_role_advice"], speech_rotation=kwargs.get("role_speech_rotation"),
        )(text)
        return True

    manager.handle_input_transcript = AsyncMock(side_effect=accept)
    manager._collect_turn_context = collect
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        page = host.active
        page.displayed = 1, time.monotonic() - (16 if other_speech == "expired" else 0)
        page._remember(SimpleNamespace(line=_REPLY))
        assert page.budget.followup_ready == (other_speech != "expired")
        if other_speech == "before":
            manager.current_speech_id = "other"
        token = manager._asr_runtime._capture_turn_token(manager._asr_lifecycle)
        assert await manager._prepare_core_voice_turn(token)
        assert manager.current_speech_id not in {"at-display", "other"}
        if other_speech == "between":
            manager.current_speech_id = "other"
        event = VoiceTranscriptEvent(turn_token=token, provider="qwen", text="刚才为什么这么说？")
        await manager._dispatch_core_asr_transcript(event, session_ref=session)
        session.submit_external_voice_turn.assert_awaited_once()
        context = session.submit_external_voice_turn.await_args.kwargs["turn_context"]
        if other_speech == "after":
            manager.current_speech_id = "other"
        if other_speech == "changed_session":
            manager.session = SimpleNamespace()
        assert (_REPLY in context.request_ephemeral().content) is (other_speech == "none")
        runtime.interrupt(manager)
        assert _REPLY not in context.request_ephemeral().content
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task


@pytest.mark.parametrize("change", ["same_role", "new_role", "two", "reopened", "role_session"])
async def test_preview_requires_confirmation_for_the_same_invitation(desk, change):
    alice, bob, host = desk
    say(alice, "/neko watch")
    sock = Socket()
    task, offer = await sock.preview(host)
    assert offer["role"] == "Alice"
    assert host.active is None and host.budget is None
    assert alice.component("viewing").invitation.identifier == offer["invitation"]
    if change == "same_role":
        say(alice, "/neko watch")
    elif change == "new_role":
        say(alice, "/neko work")
        say(bob, "/neko watch")
    elif change == "two":
        say(bob, "/neko watch")
    elif change == "reopened":
        alice.manager.websocket = None
    else:
        alice.manager.session = SimpleNamespace()
    sock.confirm(offer)
    await sock.next("reselect")
    await task
    assert host.active is None and host.budget is None
    for owner in alice, bob:
        owner.manager._config_manager.aget_model_api_config.assert_not_awaited()
    if change in {"new_role", "same_role"}:
        second = Socket()
        task, fresh = await second.preview(host)
        assert fresh["role"] == ("Bob" if change == "new_role" else "Alice")
        assert fresh["invitation"] != offer["invitation"]
        second.confirm(fresh)
        await second.next("ready")
        second.inbox.put_nowait({"kind": "revoke"})
        await task


async def test_replacement_ends_open_preview_before_user_clicks(desk):
    alice, _, host = desk
    say(alice, "/neko watch")
    sock = Socket()
    task, offer = await sock.preview(host)
    say(alice, "/neko watch")
    await sock.next("reselect")
    await task
    assert alice.component("viewing").invitation.identifier != offer["invitation"]


async def test_local_setup_is_separate_from_inviting_and_can_be_forgotten(desk, tmp_path):
    alice, _, _ = desk
    controller = alice.manager.websocket
    controller.send_json = AsyncMock()
    directory = tmp_path / "first"
    host = browser.BrowserHost(state_dir=directory, pair=paired)

    async def command(host, op, **target):
        await host.control(alice.manager, controller, {"action": "browser_pairing", "op": op, **target})
        return controller.send_json.await_args.args[0]

    assert not terminal_control._is_mirrored_type("browser_pairing")
    assert await host.guide(alice.manager, controller, "first-watch")
    assert controller.send_json.await_args.args[0] == {
        "type": "browser_pairing", "state": "unpaired", "prompt": True, "request_id": "first-watch",
    }
    assert not directory.exists()
    assert alice.component("viewing").invitation is None
    pending = await command(host, "begin")
    assert pending["state"] == "pending" and pending["expiresIn"] == 300000
    assert len(pending["code"]) == 43
    assert "code" not in await command(host, "status")
    assert not directory.exists()
    assert (await command(host, "cancel"))["state"] == "unpaired"
    assert not directory.exists()
    assert (await command(host, "begin"))["state"] == "pending"
    host.depart(controller)
    assert (await command(host, "status"))["state"] == "unpaired"
    assert (await command(host, "begin"))["state"] == "pending"
    sock = Socket()
    await host.serve(sock)
    assert await sock.next("reselect") == {"kind": "reselect"}
    completed = controller.send_json.await_args.args[0]
    assert set(completed) == {"type", "state", "pairing_id"}
    assert completed["type"] == "browser_pairing" and completed["state"] == "paired"
    assert host.active is None and not await host.guide(alice.manager, controller)
    host = browser.BrowserHost(state_dir=directory, pair=paired)
    reopened = await command(host, "status")
    assert reopened["state"] == "paired" and reopened["pairing_id"] != completed["pairing_id"]
    assert (await command(host, "forget"))["state"] == "changed"
    assert (await command(host, "forget", pairing_id=completed["pairing_id"]))["state"] == "changed"
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    assert (await command(host, "forget", pairing_id=reopened["pairing_id"]))["state"] == "unpaired"
    await task
    assert host.active is None
    restarted = browser.BrowserHost(state_dir=directory, pair=paired)
    assert (await command(restarted, "status"))["state"] == "unpaired"


async def test_completed_v1_setup_still_opens_without_a_new_code(desk, tmp_path):
    # Existing format from before staged commits, using the synthetic desk only.
    alice, _, _ = desk
    saved = tmp_path / "browser_viewing" / "pair-v1"
    saved.parent.mkdir()
    saved.write_bytes(_ID.encode("ascii") + bytes(32))
    host = browser.BrowserHost(state_dir=tmp_path, pair=paired)
    controller = alice.manager.websocket
    controller.send_json = AsyncMock()
    await host.control(alice.manager, controller, {"action": "browser_pairing", "op": "status"})
    assert controller.send_json.await_args.args[0]["state"] == "paired"
    assert not await host.guide(alice.manager, controller)
    assert host.active is None


@pytest.mark.parametrize("finish", ["cancel", "depart", "timeout", "complete"])
async def test_first_setup_can_end_while_storage_is_busy(desk, tmp_path, monkeypatch, finish):
    from main_routers import browser_pairing

    alice, _, _ = desk
    manager = alice.manager
    controller = manager.websocket
    controller.send_json = AsyncMock()
    host = browser.BrowserHost(state_dir=tmp_path, pair=paired)

    async def command(target, op):
        await target.control(manager, controller, {"action": "browser_pairing", "op": op})
        return controller.send_json.await_args.args[0]["state"]

    # The normal disk write finishes, but the worker has not yet returned
    # to the event loop to accept or decline this first pairing.
    written, resume = asyncio.Event(), asyncio.Event()
    through = browser_pairing.to_thread_through_cancellation
    clock = Mock(return_value=time.monotonic())
    monkeypatch.setattr(browser_pairing, "time", SimpleNamespace(monotonic=clock))

    async def slow_write(*args, **kwargs):
        result = await through(*args, **kwargs)
        if not written.is_set():
            written.set()
            await resume.wait()
        return result

    monkeypatch.setattr(browser_pairing, "to_thread_through_cancellation", slow_write)
    assert await command(host, "begin") == "pending"
    setup = asyncio.create_task(host.serve(Socket()))
    cancel = None
    try:
        await asyncio.wait_for(written.wait(), 3)
        if finish == "cancel":
            cancel = asyncio.create_task(command(host, "cancel"))
            await asyncio.sleep(0)  # deliver this click before the write returns
        elif finish == "depart":
            host.depart(controller)
        elif finish == "timeout":
            clock.return_value += browser_pairing._SETUP_SECONDS
    finally:
        resume.set()
        await setup

    expected = "paired" if finish == "complete" else "unpaired"
    if cancel:
        assert await cancel == expected
    if finish == "complete":
        assert await command(host, "cancel") == "paired"  # cannot undo a completed pairing
    else:
        assert all(c.args[0]["state"] != "paired" for c in controller.send_json.await_args_list)
    assert await command(host, "status") == expected
    reopened = browser.BrowserHost(state_dir=tmp_path, pair=paired)
    assert await command(reopened, "status") == expected
    assert await reopened.guide(manager, controller) == (finish != "complete")


async def test_unpaired_host_never_previews_or_consumes_an_invitation(desk, tmp_path):
    alice, _, _ = desk
    say(alice, "/neko watch")
    invite = alice.component("viewing").invitation
    assert invite is not None
    host = browser.BrowserHost(state_dir=tmp_path / "unpaired", pair=paired)
    sock = Socket()
    await host.serve(sock)
    assert sock.outbox.empty() and host.active is None
    assert alice.component("viewing").invitation is invite
    alice.manager._config_manager.aget_model_api_config.assert_not_awaited()


async def _watch_chat(monkeypatch, tmp_path, *, already_paired=False):
    from main_logic import core
    from tests.unit.test_offline_reply_ownership import _text, _wire_text_path
    from tests.unit.test_terminal_control import _two_terminals

    _local_browser_environment(monkeypatch)
    terminal_control.reset_for_tests()
    host = browser.BrowserHost(state_dir=tmp_path / "state", pair=paired)
    if already_paired:
        host._book._paired = Pairing(_ID, bytes(32))
    monkeypatch.setattr(browser, "browser_host", host)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", Mock())
    session, manager, _ = _wire_text_path(monkeypatch)
    manager.input_mode = "text"
    manager.cleanup = AsyncMock()
    session.script = [[_text("ok"), _text("", "stop")]]
    monkeypatch.setattr(core, "process_screen_data", AsyncMock(side_effect=lambda data: data))
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Lan": manager})
    _, _, sender, sender_task, reader, reader_task = await _two_terminals(monkeypatch, manager)
    connection = HTTPConnection(scope(path="/ws/Lan", origin="http://127.0.0.1:48911"))
    for window in sender, reader:
        window.client, window.url, window.headers = connection.client, connection.url, connection.headers
    return session, manager, sender, sender_task, reader, reader_task


@pytest.mark.parametrize("phase", ["staged", "starting", "accepted", "image_only", "overflow", "replaying"])
async def test_disconnected_sender_releases_only_uncaptioned_attachments(monkeypatch, tmp_path, phase):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _text, _turn_ends
    from tests.unit.test_terminal_control import _close, _hand_over

    session, manager, old, old_task, new, new_task = await _watch_chat(monkeypatch, tmp_path)
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.01)
    image = dict(action="stream_data", input_type="user_image", request_id="same")
    caption = dict(action="stream_data", input_type="text", source="react-chat-window", request_id="same")
    overflow = phase in ("overflow", "replaying")
    buffered = phase in ("starting", "accepted") or overflow
    standalone = phase == "image_only" or overflow
    try:
        if buffered:
            manager.session_ready = False
            manager._starting_session_count = 1
        first_id = "accepted" if overflow else "same"
        old.push({**image, "request_id": first_id, "data": _png_b64(16, 16)})
        if phase == "accepted" or overflow:
            session.script.append([_text("ok"), _text("", "stop")])
            old.push({**caption, "request_id": first_id, "data": "first"})
            await until(lambda: any(item["input_type"] == "text" for item in manager.pending_input_data))
        if overflow:
            # One more than the late-frame history. The oldest photo must not
            # reappear after disconnect even if its ID is no longer remembered.
            uncaptioned = _png_b64(20, 20)
            for index in range(64 if phase == "replaying" else 65):
                old.push({**image, "request_id": f"lost-{index}" if index else "same", "data": uncaptioned})
        if standalone:
            old.push({**image, "input_kind": "image_only", "request_id": "standalone", "data": _png_b64(32, 32)})
        old.push({"action": "ping"})
        await until(lambda: {"type": "pong"} in old.frames())
        if buffered:
            # Startup has acknowledged readiness but the scheduled replay has not run.
            manager._starting_session_count = 0
            manager.session_ready = True
            manager._pending_input_flush_scheduled = object()

        async def hand_over_and_disconnect():
            await _hand_over(old, new)
            new.push({**image, "data": _png_b64(24, 24)})
            new.push({"action": "ping"})
            await until(lambda: {"type": "pong"} in new.frames())
            await _close((old, old_task))

        if phase == "replaying":
            from main_logic import core

            replays = []

            async def leave_mid_replay():
                # The 65th image arrives after replay has detached the first 64.
                old.push({**image, "request_id": "lost-64", "data": uncaptioned})
                old.push({"action": "ping"})
                await until(lambda: old.frames().count({"type": "pong"}) == 2)
                await hand_over_and_disconnect()

            async def validate(data):
                # Core logs and drops an error raised here, then validates the
                # next photo. Keep the outcome for the test, and run this once.
                if not replays:
                    replays.append(asyncio.ensure_future(leave_mid_replay()))
                    await asyncio.wait(replays)
                return data

            monkeypatch.setattr(core, "process_screen_data", validate)
        else:
            await hand_over_and_disconnect()
        if buffered:
            manager._pending_input_flush_scheduled = None
            await manager._flush_pending_input_data()
        if phase == "replaying":
            await replays[0]
        assert old_task.done() and manager.websocket is new
        # Check before any new caption can consume or hide a stale entry.
        expected = [(32, 32), (24, 24)] if standalone else [(24, 24)]
        assert [_decode(data).size for data in session._pending_images] == expected
        if phase == "accepted" or overflow:
            assert [_decode(data).size for data in _attached_b64(session.requests)] == [(16, 16)]
        else:
            assert not session.requests
        if standalone:
            return  # The other terminal should not submit the standalone photo.
        previous = len(session.requests)
        new.push({**caption, "data": "describe"})
        await until(lambda: len(_turn_ends(manager)) == previous + 1)
        assert [_decode(data).size for data in _attached_b64(session.requests[-1:])] == [(24, 24)]
        assert not session.has_pending_images()
    finally:
        await _close((old, old_task), (new, new_task))
        terminal_control.reset_for_tests()


def _pause_pairing_status(monkeypatch):
    checking, resume = asyncio.Event(), asyncio.Event()
    control = browser.PairingBook.control

    async def delayed_status(*args, **kwargs):
        status = await control(*args, **kwargs)
        checking.set()
        await resume.wait()
        return status

    monkeypatch.setattr(browser.PairingBook, "control", delayed_status)
    return checking, resume


@pytest.mark.parametrize("new_submission", ["after_prompt", "after_lookup", "image_during_lookup", "turn_during_lookup"])
async def test_watch_guidance_handover_isolates_same_id_photos(monkeypatch, tmp_path, new_submission):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _turn_ends
    from tests.unit.test_terminal_control import _close, _hand_over, _request

    session, manager, old, old_task, new, new_task = await _watch_chat(monkeypatch, tmp_path)
    checking, resume = _pause_pairing_status(monkeypatch)
    monkeypatch.setattr(terminal_control, "REPLY_START_GRACE_S", 0.01)
    image = dict(action="stream_data", input_type="user_image", request_id="same")
    text = dict(action="stream_data", input_type="text", request_id="same", source="react-chat-window")
    try:
        old.push({**image, "data": _png_b64(16, 16)})
        old.push({**text, "data": "/neko watch"})
        await asyncio.wait_for(checking.wait(), 3)
        if new_submission == "after_prompt":
            resume.set()
            await until(lambda: any(f.get("prompt") for f in old.frames()))
            await _hand_over(old, new)
        else:
            # The old loop cannot answer while waiting for pairing status.
            monkeypatch.setattr(terminal_control, "CHECK_REPLY_TIMEOUT_S", 0.01)
            _request(new, "take_now")
            await until(lambda: new.control("role")[-1]["role"] == "controller")
        assert manager.websocket is new

        photo = {**image, "data": _png_b64(24, 24)}
        caption = {**text, "data": "describe"}
        if new_submission != "after_lookup":
            new.push(photo)
            new.push({"action": "ping"})
            await until(lambda: {"type": "pong"} in new.frames())
        if new_submission == "turn_during_lookup":
            new.push(caption)
            await until(lambda: _turn_ends(manager))

        resume.set()
        old.push({"action": "ping"})
        await until(lambda: {"type": "pong"} in old.frames())
        if new_submission == "after_lookup":
            assert not session.has_pending_images()
            new.push(photo)
        if new_submission != "turn_during_lookup":
            new.push(caption)
            await until(lambda: _turn_ends(manager))

        assert not any(f.get("prompt") for f in new.frames())
        assert any(f.get("prompt") for f in old.frames()) == (new_submission == "after_prompt")
        assert [frame.get("request_id") for frame in _turn_ends(manager)] == ["same"]
        assert len(session.requests) == 1
        assert [_decode(data).size for data in _attached_b64(session.requests)] == [(24, 24)]
        assert not session.has_pending_images()
    finally:
        resume.set()
        await _close((old, old_task), (new, new_task))
        terminal_control.reset_for_tests()


@pytest.mark.parametrize("case", ["unpaired", "paired", "late", "starting", "cancel_notice", "cancel_lookup"])
async def test_watch_guidance_retires_only_its_own_photos(monkeypatch, tmp_path, case):
    from tests.unit.test_offline_provider_frame_publish import _attached_b64, _decode, _png_b64
    from tests.unit.test_offline_reply_ownership import _turn_ends
    from tests.unit.test_terminal_control import _close

    session, manager, sender, sender_task, reader, reader_task = await _watch_chat(
        monkeypatch, tmp_path, already_paired=case == "paired",
    )
    try:
        if case == "starting":
            manager.session_ready = False
            manager._starting_session_count = 1
        if case == "cancel_lookup":
            blocked, _ = _pause_pairing_status(monkeypatch)
        if case == "cancel_notice":
            blocked = asyncio.Event()
            send = sender.send_json

            async def block_prompt(body):
                if body.get("type") == "browser_pairing" and body.get("prompt"):
                    blocked.set()
                    await asyncio.Future()
                await send(body)

            sender.send_json = block_prompt
        frame = dict(action="stream_data", input_type="user_image", request_id="watch", data=_png_b64(16, 16))
        other = _png_b64(24, 24)
        sender.push({**frame, "request_id": "other", "data": other})
        if case != "late":
            sender.push(frame)
        sender.push({
            "action": "stream_data", "input_type": "text", "source": "react-chat-window",
            "request_id": "watch", "data": "/neko watch",
        })
        if case == "paired":
            await until(lambda: _turn_ends(manager))
            assert len(session.requests) == 1
            assert [_decode(data).size for data in _attached_b64(session.requests)] == [(16, 16)]
            assert any(part.get("text") == "/neko watch" for part in session.requests[0][-1].content)
            assert not any(f.get("type") == "browser_pairing" for f in sender.frames())
        elif case in ("cancel_notice", "cancel_lookup"):
            await asyncio.wait_for(blocked.wait(), 2)
            if case == "cancel_notice":
                # The prompt has already claimed the command, even if its write stalls.
                assert session._pending_images == [other]
            sender_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sender_task
            assert not session.requests
        else:
            await until(lambda: any(f.get("prompt") and f.get("request_id") == "watch" for f in sender.frames()))
            if case == "late":
                sender.push(frame)
                sender.push({"action": "ping"})
                await until(lambda: any(f.get("type") == "pong" for f in sender.frames()))
            if case == "starting":
                manager._starting_session_count = 0
                manager.session_ready = True
                await manager._flush_pending_input_data()
            assert not session.requests
        if case in ("cancel_notice", "cancel_lookup"):
            # Disconnect also releases the sender's other photo, which never got a caption.
            assert not session.has_pending_images()
            assert not manager._request_staged_images
        else:
            assert len(session._pending_images) == 1 and session._pending_images[0] == other
            assert len(manager._request_staged_images) == 1
            assert manager._request_staged_images[0][1] is session._pending_images[0]
    finally:
        await _close((reader, reader_task))
        if not sender_task.cancelled():
            await _close((sender, sender_task))
        terminal_control.reset_for_tests()


@pytest.mark.parametrize("finish", ["cancel", "pair"])
async def test_first_watch_guidance_stays_local_and_next_chat_is_ordinary(monkeypatch, tmp_path, finish):
    from tests.unit.test_terminal_control import _close, _two_terminals

    _local_browser_environment(monkeypatch)
    terminal_control.reset_for_tests()
    host = browser.BrowserHost(state_dir=tmp_path / "state", pair=paired)
    monkeypatch.setattr(browser, "browser_host", host)
    manager, _, sender, sender_task, reader, reader_task = await _two_terminals(monkeypatch)
    manager.lanlan_name = "Lan"
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Lan": manager})
    connection = HTTPConnection(scope(path="/ws/Lan", origin="http://127.0.0.1:48911"))
    sender.client, sender.url, sender.headers = connection.client, connection.url, connection.headers

    def notices(window):
        return [frame for frame in window.frames() if frame.get("type") == "browser_pairing"]

    try:
        chat = dict(action="stream_data", input_type="text", source="react-chat-window")
        sender.push({**chat, "data": "/neko watch", "request_id": "first-watch"})
        await until(lambda: notices(sender))
        assert notices(sender) == [{
            "type": "browser_pairing", "state": "unpaired", "prompt": True, "request_id": "first-watch",
        }]
        sender.push({"action": "browser_pairing", "op": "begin"})
        await until(lambda: notices(sender)[-1]["state"] == "pending")
        if finish == "cancel":
            sender.push({"action": "browser_pairing", "op": "cancel"})
            await until(lambda: notices(sender)[-1]["state"] == "unpaired")
        else:
            await host.serve(Socket())
            await until(lambda: notices(sender)[-1]["state"] == "paired")
        sender.push({**chat, "data": "你好", "request_id": "next-chat"})
        await until(lambda: any(kind == "stream_data" for kind, _ in manager.calls))
        assert [data["data"] for kind, data in manager.calls if kind == "stream_data"] == ["你好"]
        assert not notices(reader)
    finally:
        await _close((reader, reader_task), (sender, sender_task))
        terminal_control.reset_for_tests()


@pytest.mark.parametrize("stage", ["preview", "paused"])
@pytest.mark.parametrize("leave", ["close", "handover"])
async def test_natural_watch_invitation_releases_its_window_without_another_frame(
    monkeypatch, tmp_path, stage, leave,
):
    from tests.unit.test_terminal_control import _close, _hand_over, _two_terminals

    _local_browser_environment(monkeypatch)
    terminal_control.reset_for_tests()
    host = browser.BrowserHost(state_dir=tmp_path, pair=paired)
    host._book._paired = Pairing(_ID, bytes(32))
    monkeypatch.setattr(browser, "browser_host", host)
    manager, _, first, first_task, second, second_task = await _two_terminals(monkeypatch)
    manager.lanlan_name = "Lan"
    manager.session = SimpleNamespace(_is_responding=False)
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": uuid.uuid4().hex}}}
    manager._config_manager = SimpleNamespace(aget_model_api_config=AsyncMock(return_value={"model": "stub"}))
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Lan": manager})
    connection = HTTPConnection(scope(path="/ws/Lan", origin="http://127.0.0.1:48911"))
    for window in first, second:
        window.client, window.url, window.headers = connection.client, connection.url, connection.headers
    owner = runtime.get_runtime(manager)
    view = owner.component("viewing")

    sock = Socket()
    sharing = None
    try:
        say(owner, "陪我看视频吧")
        assert view.invitation.controller is first
        if stage == "preview":
            sharing, _ = await sock.preview(host)
        else:
            sharing = await sock.start(host)
            assert host.active.paused
        assert not sharing.done()
        if leave == "handover":
            await _hand_over(first, second)
        else:
            await _close((first, first_task))
        # No new browser input, neither a heartbeat nor another playback sample.
        done, _ = await asyncio.wait({sharing}, timeout=1)
        assert sharing in done
        assert view.invitation is None and host.active is None
        if stage == "preview":
            await sock.next("reselect")
        if leave == "handover":
            say(owner, "陪我看视频吧")
            assert view.invitation.controller is second
            if stage == "paused":
                sock = Socket()
                sharing = await sock.start(host)
            await _close((first, first_task))
            if stage == "paused":
                assert host.active.current() and not sharing.done()
            else:
                assert view.invitation.controller is second
    finally:
        if sharing:
            sock.inbox.put_nowait({"kind": "revoke"})
            await asyncio.gather(sharing, return_exceptions=True)
        await _close((second, second_task), (first, first_task))
        owner.revoke()
        terminal_control.reset_for_tests()


async def test_chat_window_exit_does_not_load_the_optional_viewer(monkeypatch):
    import sys
    from tests.unit.test_terminal_control import _close, _two_terminals

    terminal_control.reset_for_tests()
    _, _, first, first_task, second, second_task = await _two_terminals(monkeypatch)
    monkeypatch.delitem(sys.modules, browser.__name__, raising=False)
    try:
        await _close((second, second_task), (first, first_task))
        assert browser.__name__ not in sys.modules
    finally:
        terminal_control.reset_for_tests()


async def test_second_invitation_withdraws_preview_without_a_click(desk):
    alice, bob, host = desk
    say(alice, "/neko watch")
    sock = Socket()
    task, offer = await sock.preview(host)
    try:
        say(bob, "/neko watch")
        await sock.next("reselect")
        assert alice.component("viewing").invitation.identifier == offer["invitation"]
        assert bob.component("viewing").invitation is not None
        assert host.active is None and host.budget is None
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task


@pytest.mark.parametrize("delay", [299, 300, 340])
async def test_expired_first_sample_does_not_replace_local_playback(desk, monkeypatch, delay):
    alice, _, host = desk
    view = alice.component("viewing")
    view.selected("old")
    view.record("old", "play", 10, time.monotonic())
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=time.monotonic, time_ns=lambda: 10**10))
    sock.inbox.put_nowait(dict(kind="resume", seq=1, position=0, rate=1, cue=None, at=10_000 - delay))
    sock.inbox.put_nowait({"kind": "revoke"})
    await task
    read = say(alice, "看到哪了？")
    answer = (read() if read else None) or ""
    assert ("last_reported_video_position_s" in answer) == (delay >= 300)


async def test_unavailable_browser_keeps_ordinary_input_for_current_window(desk, monkeypatch):
    alice, _, host = desk
    manager = alice.manager
    controller = manager.websocket
    controller.send_json = AsyncMock()
    monkeypatch.setattr(browser, "_control_current", lambda *_: False)
    assert not await host.guide(manager, controller, "ordinary-watch")
    controller.send_json.assert_not_awaited()
    await host.control(manager, controller, {"op": "status", "request_id": "local-status"})
    assert controller.send_json.await_args.args[0] == {
        "type": "browser_pairing", "state": "disabled", "request_id": "local-status",
    }
    manager.websocket = None
    assert await host.guide(manager, controller, "stale-watch")


async def test_unfinished_forget_can_be_retried_after_reopening(desk, monkeypatch, tmp_path):
    alice, _, _ = desk
    controller = alice.manager.websocket
    controller.send_json = AsyncMock()
    directory = tmp_path / "retry"
    host = browser.BrowserHost(state_dir=directory, pair=paired)

    async def operation(op, **target):
        await host.control(alice.manager, controller, {"action": "browser_pairing", "op": op, **target})
        return controller.send_json.await_args.args[0]["state"]

    assert await operation("begin") == "pending"
    await host.serve(Socket())
    assert await operation("status") == "paired"
    pairing_id = controller.send_json.await_args.args[0]["pairing_id"]
    with monkeypatch.context() as local:
        local.setattr(host._book, "_remove", Mock(side_effect=OSError("busy")))
        assert await operation("forget", pairing_id=pairing_id) == "forget_failed"
        assert await operation("status") == "forget_failed"
        assert await operation("begin") == "forget_failed"
    assert await operation("status") == "forget_failed"
    assert controller.send_json.await_args.args[0]["pairing_id"] == pairing_id
    assert await operation("forget", pairing_id=pairing_id) == "unpaired"
    host = browser.BrowserHost(state_dir=directory, pair=paired)
    assert await operation("status") == "unpaired"


async def test_pairing_replies_follow_the_issuing_request(desk, tmp_path):
    alice, _, _ = desk
    controller = alice.manager.websocket
    controller.send_json = AsyncMock()
    host = browser.BrowserHost(state_dir=tmp_path / "prompt", pair=paired)
    for op in ("status", "begin", "cancel", "status", "begin"):
        identifier = str(uuid.uuid4())
        await host.control(alice.manager, controller, {"op": op, "request_id": identifier})
        assert controller.send_json.await_args.args[0].get("request_id") == identifier
    await host.serve(Socket())
    confirmed = controller.send_json.await_args.args[0]
    assert confirmed == {
        "type": "browser_pairing", "state": "paired", "request_id": identifier,
        "pairing_id": confirmed["pairing_id"],
    }
    assert uuid.UUID(hex=confirmed["pairing_id"]).hex == confirmed["pairing_id"]


@pytest.mark.parametrize("when", ["new_setup", "new_sharing", "retry"])
async def test_old_unpair_confirmation_cannot_stop_a_new_pairing(desk, tmp_path, monkeypatch, when):
    alice, bob, _ = desk
    for owner in (alice, bob):
        owner.manager.websocket.send_json = AsyncMock()
    directory = tmp_path / "two-panels"
    host = browser.BrowserHost(state_dir=directory, pair=paired)

    async def request(owner, op, shown=None):
        manager = owner.manager
        message = {"op": op, "request_id": uuid.uuid4().hex}
        if shown is not None:
            message["pairing_id"] = shown.get("pairing_id")
        await host.control(manager, manager.websocket, message)
        return manager.websocket.send_json.await_args.args[0]

    await request(alice, "begin")
    await host.serve(Socket())
    old = await request(alice, "status")
    assert old["state"] == "paired"
    if when == "retry":
        with monkeypatch.context() as local:
            local.setattr(host._book, "_remove", Mock(side_effect=OSError("busy")))
            old = await request(alice, "forget", old)
            assert old["state"] == "forget_failed"
    bob_panel = await request(bob, "status")
    assert (await request(bob, "forget", bob_panel))["state"] == "unpaired"
    assert (await request(bob, "begin"))["state"] == "pending"
    if when == "new_setup":
        assert (await request(alice, "forget", old))["state"] == "changed"
        assert (await request(bob, "status"))["state"] == "pending"
    await host.serve(Socket())
    say(bob, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        sock.frame(0, kind="resume")
        await until(lambda: host.active and not host.active.paused)
        page = host.active
        late = await request(alice, "forget", old)
        assert host.active is page and page.current() and not task.done()
        assert late["state"] == "changed"
        fresh = await request(alice, "status")
        assert fresh["state"] == "paired" and fresh["pairing_id"] != old["pairing_id"]
        assert (await request(alice, "forget", fresh))["state"] == "unpaired"
    finally:
        sock.inbox.put_nowait({"kind": "revoke"})
        await task
    assert host.active is None
