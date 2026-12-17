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
from main_routers import shared_state, terminal_control
from utils.host_origin_guard import HostOriginGuardMiddleware

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
_ID = "b" * 32
_START = {"kind": "start", "captions": True, "analysis": True}
_REPLY = "加班倒挺守时的。"


def scope(*, path="/ws/companion/visible", origin=f"chrome-extension://{_ID}"):
    return dict(type="websocket", path=path, scheme="ws", server=("127.0.0.1", 48911),
                client=("127.0.0.1", 1234), query_string=b"",
                headers=[(b"host", b"127.0.0.1:48911"), (b"origin", origin.encode())])


def say(owner, text):
    runtime.interrupt(owner.manager)
    return expression.begin(owner, text, "text")


@pytest.fixture
def desk(monkeypatch, request):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_BROWSER_VIEWING", "1")
    monkeypatch.setenv("NEKO_BROWSER_CAPTION_LIMIT", "360")
    monkeypatch.setenv("NEKO_BROWSER_COMPANION_EXTENSION_ID", _ID)
    monkeypatch.delenv("NEKO_BEHIND_PROXY", raising=False)
    terminal_control.reset_for_tests()
    managers = {}
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: managers)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())

    def create(name):
        controller = HTTPConnection(scope(path=f"/ws/{name}", origin="http://127.0.0.1:48911"))
        manager = managers[name] = SimpleNamespace(
            lanlan_name=name, websocket=controller, session=SimpleNamespace(),
            lanlan_basic_config={name: {"_reserved": {"character_uid": uuid.uuid4().hex}}},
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
    host = browser.BrowserHost()
    yield alice, bob, host
    alice.revoke()
    bob.revoke()
    terminal_control.reset_for_tests()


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

    async def start(self, host):
        self.inbox.put_nowait(_START)
        task = asyncio.create_task(host.serve(self))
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
    sock.inbox.put_nowait({**_START, "analysis": reason != "no_analysis"})
    await host.serve(sock)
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
        if outcome == "expired":
            view.invitation.expires = 0
        if outcome == "no_model":
            alice.manager._config_manager.aget_model_api_config.return_value = {}
        if outcome == "send_timeout":
            sock.send_json = AsyncMock(side_effect=TimeoutError)
        sock.inbox.put_nowait({**_START, "analysis": outcome != "declined"})
        await host.serve(sock)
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


@pytest.mark.parametrize("outcome", ["failure", "abstain", "invalid", "malformed"])
async def test_spent_review_has_one_outcome(desk, monkeypatch, outcome):
    alice, _, host = desk
    llm = client(monkeypatch)
    if outcome == "failure":
        llm.ainvoke.side_effect = RuntimeError("synthetic service error")
    else:
        llm.ainvoke.return_value.content = {"abstain": "{}", "invalid": '{"line":"hi"}', "malformed": "!"}[outcome]
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        pair(sock)
        await until(lambda: host.budget.attempts and not host.budget._busy)
        b = host.budget
        assert (b.failed, b.abstained, b.rejected, b.malformed) == (
            outcome == "failure", outcome == "abstain", outcome == "invalid", outcome == "malformed",
        )
        assert b.attempts == 1 and sock.outbox.empty()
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


def pair(sock):
    sock.frame(0, dict(key="one", start=0, end=0.1, text="谁说这回绝不加班？"), "resume")
    sock.frame(0.1, dict(key="two", start=0.1, end=0.25, text="结果又是凌晨两点。"))


def client(monkeypatch):
    response = SimpleNamespace(
        content=json.dumps({"setup": 0, "earlier": "绝不加班", "now": "凌晨两点",
                            "relation": "reversal", "line": _REPLY}),
        response_metadata={"finish_reason": "stop"}, usage={"prompt_tokens": 23, "completion_tokens": 8},
    )
    llm = SimpleNamespace(ainvoke=AsyncMock(return_value=response), aclose=AsyncMock())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=llm))
    return llm


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.005)


async def test_only_the_readable_line_reaches_its_next_question(desk, monkeypatch):
    alice, bob, host = desk
    llm = client(monkeypatch)
    say(alice, "/neko watch")
    sock = Socket()
    task = await sock.start(host)
    try:
        pair(sock)
        await until(lambda: host.budget.prepared or host.budget.failed)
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
