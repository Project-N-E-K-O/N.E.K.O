"""Installed roles use real local originals; only the clock and chat display are synthetic."""

import asyncio
import base64
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic import hobby_preview
from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import action_confirm, expression, install_life, install_work, runtime
from tests.support.loop_waits import wait_until
from tests.unit.test_installed_work import _role, _say


def _studio_wall_time(today, seconds):
    """Start at noon. A calendar jump advances at least to the next midnight.

    A 20-hour gap can already cross that boundary. Do not add another day
    to the gap or turn the calendar jump into earned desk seconds.
    """
    origin = datetime.combine(today(), time(12)).timestamp()

    def read():
        nonlocal origin
        elapsed = seconds()
        origin = max(origin, datetime.combine(today(), time.min).timestamp() - elapsed)
        return origin + elapsed

    return read


@pytest.fixture
def desk(tmp_path, monkeypatch):
    from utils import preferences

    settings = {"companionHobbies": True}
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value=settings))
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    monkeypatch.delenv("NEKO_FOCUS_TIMER", raising=False)
    now = [0.0]
    day = [date(2026, 12, 14)]
    wall_time = _studio_wall_time(lambda: day[0], lambda: now[0])
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now[0]))

    def open_role(key="a", *, root=tmp_path):
        owner = _role(key)
        owner.manager._config_manager = SimpleNamespace(app_docs_dir=root)
        owner.manager.render_chat_blocks = AsyncMock(return_value=True)
        owner.manager.session = object()
        owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
        install_life.install(owner)
        life = owner.component("life")
        life.today = lambda: day[0]
        life.wall_time = wall_time
        return owner, life

    return open_role, settings, now, day


async def _answer(owner, choice="yes"):
    manager = owner.manager
    managers = {manager.lanlan_name: manager}
    await owner.component("life").settle()
    await asyncio.sleep(0)  # Let the mock page receive the question.
    frame, = action_confirm.waiting_rows(managers, action_scope="controller")
    return await action_confirm.answer(frame["task_id"], {
        "question_id": frame["question_id"], "choice": choice,
    }, managers, action_scope="controller")


async def _show(owner, text):
    runtime.interrupt(owner.manager)
    assert await install_life.try_local_read(owner, text)
    await owner.component("life").settle()


@pytest.mark.asyncio
async def test_autonomous_resume_and_show_original(desk):
    open_role, settings, now, day = desk
    a, life = open_role()
    b, idle = open_role("b")
    _say(a, "一起工作吧")
    await life.settle()
    first = life.work
    assert first and first.stage == 1 and idle.work is None
    assert not HobbyLedger(*idle.identity, create=False).path.exists()
    now[0] = 900
    _say(a, "/neko leisure")
    await life.settle()
    assert life.work.id == first.id and life.work.stage == 2
    assert life.pending_seconds() == 0
    await a.aclose()
    now[0] += 72000
    day[0] += timedelta(days=1)
    other, fresh = open_role()
    _say(other, "/neko work")
    await fresh.settle()
    assert fresh.work == life.work
    now[0] += 1800
    await other.aclose()
    assert fresh.work.id == first.id and fresh.work.complete
    user, last = open_role()
    await _show(user, "/neko show " + first.kind)
    shown = user.manager.render_chat_blocks
    shown.assert_awaited_once()
    card, = shown.await_args.args[0]
    assert shown.await_args.kwargs["source"] == "system"
    assert card["type"] == ("text" if first.kind == "journal" else "image")
    assert last.work.content == fresh.work.content
    if first.kind == "journal":
        assert card["text"] == last.work.content and card["plain_text"]
    else:
        assert base64.b64decode(card["url"].split(",")[1]).decode() == last.work.content
    await _show(user, "/neko show book")
    assert first.title in shown.await_args.args[0][0]["text"]
    current = _say(user, "/neko book")
    await last.settle()
    assert json.loads(current())["book"][first.kind]["completed"] == 1
    assert last.work.id == first.id and not idle.writing
    await b.aclose()
    await user.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("color,paint", [("blue", "#142342"), ("orange", "#40223b"), ("mint", "#163943")])
async def test_first_color_request_precedes_any_draft_and_is_used_once(desk, color, paint):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    try:
        ledger = HobbyLedger(*studio.identity, create=False)
        assert not ledger.path.exists()
        receipt = _say(owner, f"/neko cover {color}")
        await studio.settle()
        assert json.loads(receipt())["studio"] == "ready"
        assert ledger.preferences() == {"next_palette": color}
        assert ledger.read() is None and studio.work is None
        _say(owner, "/neko work")
        await studio.settle()
        assert studio.work.kind == "cover"
        now[0] += 2700
        _say(owner, "/neko leisure")
        await studio.settle()
        assert studio.work.complete and paint in studio.work.content
        assert ledger.preferences() == {}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_preference_queries_and_disabled_color_do_not_create_a_ledger(desk):
    open_role, settings, _, _ = desk
    owner, studio = open_role()
    try:
        path = HobbyLedger(*studio.identity, create=False).path
        for command in ("/neko preferences", "/neko cover clear", "/neko prefer next clear"):
            read = _say(owner, command)
            await studio.settle()
            if command == "/neko preferences":
                assert json.loads(read())["preferences"] == {}
            assert not path.exists()
        settings["companionHobbies"] = False
        _say(owner, "/neko cover mint")
        await studio.settle()
        assert not path.exists() and studio.work is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no_page", "decline", "interrupt", "reload", "off"])
async def test_long_term_preference_is_not_written_without_current_approval(desk, case):
    open_role, settings, *_ = desk
    owner, studio = open_role()
    try:
        ledger = HobbyLedger(*studio.identity, create=False)
        if case == "no_page":
            owner.manager.websocket = None
        read = _say(owner, "以后的歌单封面用薄荷绿吧")
        await studio.settle()
        assert not ledger.path.exists()
        if case == "no_page":
            assert not action_confirm.pending(owner)
            assert json.loads(read())["studio"] == "not_applied"
            return
        assert action_confirm.pending(owner)
        assert json.loads(read())["studio"] == "pending"
        if case == "decline":
            assert await _answer(owner, "no") == "declined"
            assert json.loads(read())["studio"] == "not_applied"
        elif case == "off":
            settings["companionHobbies"] = False
            assert await _answer(owner) == "not_taken"
        elif case == "reload":
            owner.manager._reload_generation = owner.reload_generation + 1
        else:
            runtime.interrupt(owner.manager)
        assert not action_confirm.pending(owner)
        assert not ledger.path.exists()
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_only_registered_commands_skip_preference_confirmation(desk):
    open_role, *_ = desk
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    try:
        for command, expected in (
            ("  /neko prefer palette orange  ", {"palette": "orange"}),
            ("/neko prefer palette mint", {"palette": "mint"}),
            ("/neko prefer palette clear", {}),
            ("/neko cover blue", {"next_palette": "blue"}),
            ("/neko cover mint", {"next_palette": "mint"}),
            ("/neko prefer next clear", {}),
            ("/neko cover mint", {"next_palette": "mint"}),
            ("/neko cover clear", {}),
            ("/neko prefer palette mint?", {}),
            ("/neko prefer palette mint and clear", {}),
        ):
            _say(owner, command)
            await studio.settle()
            assert not action_confirm.pending(owner)
            assert book.preferences() == expected
        _say(owner, "以后的歌单封面用薄荷绿吧")
        await studio.settle()
        assert action_confirm.pending(owner)
        assert book.preferences() == {}
        assert await _answer(owner) == "applied"
        assert book.preferences() == {"palette": "mint"}
        _say(owner, "以后的歌单封面颜色你定吧")
        assert await _answer(owner, "no") == "declined"
        assert book.preferences() == {"palette": "mint"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_explicit_command_still_checks_session_after_settings_read(desk, monkeypatch):
    open_role, *_ = desk
    owner, studio = open_role()

    async def replace_session(_):
        owner.manager.session = object()
        return True

    try:
        monkeypatch.setattr(install_work, "selected", replace_session)
        _say(owner, "/neko prefer palette mint")
        await studio.settle()
        assert not action_confirm.pending(owner)
        assert not HobbyLedger(*studio.identity, create=False).path.exists()
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["prior", "shelved", "changed"])
async def test_next_color_only_changes_an_occupied_slot_after_confirmation(desk, kind):
    open_role, _, _, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        if kind == "shelved":
            ledger.visit(day[0], choice="cover")
            ledger.visit(day[0], choice="journal")
        else:
            ledger.prefer("next_palette", "blue")
        before = ledger.preferences()
        _say(owner, "这次的歌单封面用薄荷绿吧")
        await studio.settle()
        assert action_confirm.pending(owner)
        assert ledger.preferences() == before
        if kind == "changed":
            ledger.prefer("next_palette", "orange")
            assert await _answer(owner) == "not_taken"
            assert ledger.preferences()["next_palette"] == "orange"
            return
        assert await _answer(owner) == "applied"
        assert ledger.preferences()["next_palette"] == "mint"
        _say(owner, "清除下一张封面的指定配色")
        assert await _answer(owner, "no") == "declined"
        assert ledger.preferences()["next_palette"] == "mint"
        _say(owner, "清除下一张封面的指定配色")
        assert await _answer(owner) == "applied"
        assert "next_palette" not in ledger.preferences()
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_text", "field"), [
    ("清除下一张封面的指定配色", "next_palette"),
    ("这次的歌单封面用薄荷绿吧", "next_palette"),
    ("以后的歌单封面颜色你定吧", "palette"),
    ("以后的歌单封面用薄荷绿吧", "palette"),
])
async def test_stale_preference_card_cannot_clear_or_replace_a_later_choice(desk, request_text, field):
    open_role, *_ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        assert ledger.prefer(field, "blue")
        _say(owner, request_text)
        await studio.settle()
        assert action_confirm.pending(owner)
        assert ledger.prefer(field, "orange")
        assert await _answer(owner) == "not_taken"
        assert ledger.preferences() == {field: "orange"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["cover", "journal"])
async def test_only_a_changed_target_draft_invalidates_cover_approval(desk, kind):
    open_role, _, _, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        assert ledger.prefer("palette", "blue")
        _say(owner, "以后的歌单封面用薄荷绿吧")
        await studio.settle()
        assert action_confirm.pending(owner)
        ledger.visit(day[0], choice=kind)
        if kind == "cover":
            assert await _answer(owner) == "not_taken"
            assert ledger.preferences() == {"palette": "blue"}
        else:
            assert await _answer(owner) == "applied"
            assert ledger.preferences() == {"palette": "mint"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_compound_feedback_needs_one_click_for_both_scopes(desk):
    open_role, _, _, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        draft = ledger.visit(day[0], choice="cover")
        ledger.advance(draft.id, seconds=2700, event_id=draft.id, selection=draft.selection)
        for choice in ("no", "yes"):
            await _show(owner, "/neko show cover")
            _say(owner, "下次蓝色，字别挡猫脸，以后的歌单封面标题温柔一点")
            await studio.settle()
            assert not ledger.preferences()
            question, = action_confirm.waiting_rows(
                {owner.manager.lanlan_name: owner.manager}, action_scope="controller",
            )
            body = question["question"]["question"]
            assert "蓝色" in body and "温柔" in body
            assert await _answer(owner, choice) == ("declined" if choice == "no" else "applied")
        assert ledger.preferences() == {"cover_title": "gentle", "next_palette": "blue"}
        _say(owner, "/neko prefer title clear")
        await studio.settle()
        assert not action_confirm.pending(owner)
        assert ledger.preferences() == {"next_palette": "blue"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_feedback_is_per_original_and_next_cover_only(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()

    async def act(text):
        read = _say(owner, text)
        await studio.settle()
        return json.loads(read()) if read else None

    async def transcript(text):
        readers = []
        expression.observe_voice(owner.manager, text, on_role_advice=readers.append)
        read, = readers
        assert read() is None
        await asyncio.sleep(0)
        assert studio.writing
        assert "completed_works" not in json.loads(read() or "{}")
        # Only the test waits for the existing local reader.
        await studio.settle()
        return read

    await act("/neko work")
    await act("/neko cover")
    await act("/neko prefer palette orange")
    now[0] += 2700
    await act("/neko leisure")
    first = studio.work
    assert first.kind == "cover" and first.complete
    compare = "你最近画完的两张歌单封面配色一样吗？"
    assert (await act(compare))["completed_works"] == {"status": "insufficient_completed_works"}
    single = await transcript(compare)
    assert json.loads(single())["completed_works"] == {"status": "insufficient_completed_works"}
    await _show(owner, "/neko show cover")
    assert single() is None
    ack = await act("这次标题很好下次用蓝色")
    assert ack["studio"] == "ready"
    assert (await act("/neko preferences"))["preferences"] == {
        "palette": "orange", "next_palette": "blue",
    }
    await owner.aclose()

    owner, studio = open_role()
    day[0] += timedelta(days=1)
    await act("/neko work")
    await act("/neko cover")
    now[0] += 2700
    await act("/neko leisure")
    assert studio.work.id != first.id and "#142342" in studio.work.content
    assert (await act("/neko preferences"))["preferences"] == {"palette": "orange"}
    second = studio.work
    await owner.aclose()

    # After restart, only the two original editions are relevant, even if the
    # standing preference for future covers is different from both of them.
    owner, studio = open_role()
    recalled = (await act(compare))["completed_works"]
    assert recalled == {
        "status": "ready", "completed_kind": "cover", "same_palette": False,
        "previous": {"title": first.title, "palette": "orange"},
        "latest": {"title": second.title, "palette": "blue"},
    }
    pair = await transcript(compare)
    assert json.loads(pair())["completed_works"] == recalled
    await act("以后的歌单封面用薄荷绿吧")
    assert await _answer(owner) == "applied"
    assert pair() is None
    assert (await act("/neko preferences"))["preferences"] == {"palette": "mint"}
    assert (await act(compare))["completed_works"] == recalled
    titles = await act("你最近画完的两张歌单封面分别叫什么名字？")
    assert titles["completed_works"]["previous"] == {"title": first.title}
    assert titles["completed_works"]["latest"] == {"title": second.title}
    await _show(owner, "/neko show cover")
    names = await transcript("你最近画完的两张歌单封面分别叫什么名字？")
    assert json.loads(names())["completed_works"] == titles["completed_works"]
    # Comparing two titles breaks the reference to the previously shown cover.
    await act("这次标题很好下次用蓝色")
    assert (await act("/neko preferences"))["preferences"] == {"palette": "mint"}
    other, unrelated = open_role("b")
    read = _say(other, compare)
    await unrelated.settle()
    assert json.loads(read())["completed_works"] == {"status": "insufficient_completed_works"}
    assert not HobbyLedger(*unrelated.identity, create=False).path.exists()
    await other.aclose()
    assert HobbyLedger(*studio.identity, create=False).read(first.id).content == first.content
    assert hobby_preview.read_book(studio.identity, require_existing=True)["skills"]["cover"]["completed"] == 2
    await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["session", "reload", "intervening_input"])
async def test_feedback_cannot_refer_to_a_cover_from_an_earlier_conversation(desk, boundary):
    open_role, _, now, _ = desk
    owner, studio = open_role()

    async def act(text):
        read = _say(owner, text)
        await studio.settle()
        return read

    try:
        owner.manager.session = object()
        await act("/neko work")
        await act("/neko cover")
        await act("/neko prefer palette orange")
        now[0] += 2700
        await act("/neko leisure")
        await _show(owner, "/neko show cover")
        owner.manager.render_chat_blocks.assert_awaited_once()
        if boundary == "session":
            owner.manager.session = object()
        elif boundary == "reload":
            owner.manager._reload_generation = owner.reload_generation + 1
        else:
            runtime.interrupt(owner.manager)
        await act("这次标题很好下次用蓝色")
        read = await act("/neko preferences")
        assert json.loads(read())["preferences"] == {"palette": "orange"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_observation_and_spoken_commands_do_not_start_studio_jobs(desk):
    open_role, *_ = desk
    owner, studio = open_role()
    expression.observe_voice(owner.manager, "你最近画完的两张歌单封面配色一样吗？")
    await asyncio.sleep(0)
    assert not studio.writing

    for text in ("/neko journal", "/neko show cover", "以后的歌单封面用薄荷绿吧"):
        readers = []
        expression.observe_voice(owner.manager, text, on_role_advice=readers.append)
        await asyncio.sleep(0)
        assert not studio.writing and readers[0]() is None
    assert studio.work is None
    owner.manager.render_chat_blocks.assert_not_awaited()
    assert not HobbyLedger(*studio.identity, create=False).path.exists()
    await owner.aclose()


@pytest.mark.asyncio
async def test_rest_and_timer_stop_resume_one_draft_without_stopping_another_role(desk):
    open_role, _, now, _ = desk
    a, first = open_role()
    b, second = open_role("b")
    try:
        _say(a, "/neko work")
        _say(b, "/neko work")
        await asyncio.gather(first.settle(), second.settle())
        draft = first.work
        assert draft.id != second.work.id
        assert not first.desk.timer.timer_in_use()

        now[0] = 900
        _say(a, "/neko rest")
        await first.desk._pending
        await first.settle()
        now[0] += 120
        status = _say(a, "/neko desk")
        await first.settle()
        assert json.loads(status())["stage"] == 2
        assert first.work.seconds == 900 and first.pending_seconds() == 0
        assert second.pending_seconds() == 1020

        _say(a, "/neko timer stop")
        await first.settle()
        assert first.desk.mode == "work" and not first.desk.timer.timer_in_use()
        assert first.work.id == draft.id
        now[0] += 1680
        _say(b, "/neko leisure")
        _say(a, "/neko leisure")
        await asyncio.gather(first.settle(), second.settle())
        assert second.work.complete and first.work.seconds == 2580
        _say(a, "/neko work")
        await first.settle()
        now[0] += 120
        _say(a, "/neko leisure")
        await first.settle()
        assert first.work.complete and first.work.id == draft.id
        book = _say(a, "/neko book")
        await first.settle()
        assert json.loads(book())["book"][draft.kind]["completed"] == 1
    finally:
        await asyncio.gather(a.aclose(), b.aclose())


@pytest.mark.asyncio
async def test_disabled_no_creation_and_late_timer_credits_focus_only(desk):
    open_role, settings, now, _ = desk
    settings["companionHobbies"] = False
    owner, studio = open_role()
    _say(owner, "/neko work")
    now[0] = 90
    _say(owner, "/neko leisure")
    await studio.settle()
    assert studio.work is None and not HobbyLedger(*studio.identity, create=False).path.exists()
    settings["companionHobbies"] = True
    _say(owner, "/neko focus")
    work = owner.component("work")
    await work._pending
    await studio.settle()
    now[0] += 2000
    work._elapsed()
    await studio.settle()
    assert studio.work.seconds == 1500 and work.read()["work"]["phase"] == "rest"
    now[0] += 300
    await owner.aclose()
    assert studio.work.seconds == 1500 and not studio.writing


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["work", "focus", "paused", "rest", "leisure", "expired"])
async def test_reopening_creation_counts_only_resumed_work(desk, mode):
    open_role, settings, now, _ = desk
    owner, life = open_role()
    try:
        timed = mode in ("focus", "paused", "expired")
        _say(owner, "/neko focus" if timed else "/neko work")
        if timed:
            await life.desk._pending
        await life.settle()
        original = life.work
        settings["companionHobbies"] = False
        now[0] = 90
        life._timer.cancel()
        life._save()
        await life.settle()
        assert life.work is None and life._timer is None
        if mode == "paused":
            life.desk.control("pause")
        elif mode in ("rest", "leisure"):
            _say(owner, "/neko " + mode)
            if mode == "rest":
                await life.desk._pending
        now[0] = 1600 if mode == "expired" else 300
        settings["companionHobbies"] = True
        if mode in ("paused", "rest", "expired"):
            _say(owner, "/neko work")
            await life.settle()
            assert life.work is None and life._since is None
        _say(owner, "/neko desk")
        await life.settle()
        assert life.work.id == original.id and life.pending_seconds() == 0
        now[0] += 5
        _say(owner, "/neko book")
        await life.settle()
        now[0] += 5
        _say(owner, "/neko leisure")
        await life.settle()
        saved = HobbyLedger(*life.identity, create=False).read(original.id)
        assert saved.seconds == (10 if mode in ("work", "focus") else 0)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["work", "focus"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_work_request_rechecks_creation_after_disabled_save(desk, monkeypatch, command, enabled):
    open_role, settings, now, _ = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko work")
        await studio.settle()
        original = studio.work
        settings["companionHobbies"] = False
        now[0] = 90
        studio._timer._run()
        await studio.settle()
        assert studio.work is None and studio._timer is None

        visits = []
        visit = HobbyLedger.visit

        def record(self, *args, **kwargs):
            visits.append(1)
            return visit(self, *args, **kwargs)

        monkeypatch.setattr(HobbyLedger, "visit", record)
        settings["companionHobbies"] = enabled
        now[0] = 300
        _say(owner, "/neko " + command)
        if command == "focus":
            await studio.desk._pending
            assert studio.desk.timer.timer_in_use()
        await studio.settle()
        assert len(visits) == int(enabled)
        if enabled:
            assert studio.work.id == original.id and studio._since == 300
        else:
            assert studio.work is studio._since is studio._timer is None
        now[0] += 10
        _say(owner, "/neko leisure")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        assert book.read(original.id).seconds == (10 if enabled else 0)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_periodic_save_keeps_the_active_draft_across_a_temporary_reload(desk):
    open_role, _, now, _ = desk
    owner, life = open_role()
    try:
        _say(owner, "/neko work")
        await life.settle()
        original = life.work
        now[0] += 90
        owner.manager._reload_pending = True
        life._timer._run()
        await life.settle()
        assert life.work == original and not life.writing
        owner.manager._reload_pending = False
        assert life._timer is not None
        now[0] += 90
        life._timer._run()
        await life.settle()
        assert life.work.id == original.id and life.work.seconds == 180
        assert HobbyLedger(*life.identity, create=False).read(original.id).seconds == 180
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["retired", "replaced"])
async def test_stale_save_never_rearms_a_detached_studio(desk, boundary):
    open_role, _, now, _ = desk
    owner, life = open_role()
    try:
        _say(owner, "/neko work")
        await life.settle()
        now[0] += 90
        owner.manager._reload_pending = True
        if boundary == "retired":
            owner.revoke()
        else:
            owner.manager._role_runtime = object()
        life._save()
        assert life._timer is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_successor_waits_for_retiring_credit_before_changing_the_draft(desk, monkeypatch):
    open_role, _, now, _ = desk
    old, retiring = open_role()
    new, successor = open_role()
    other, independent = open_role("b")
    blocked, release = asyncio.Event(), asyncio.Event()
    perform = retiring._perform

    async def slow_close(change):
        if change.command == "credit":
            blocked.set()
            await release.wait()
        await perform(change)

    try:
        _say(old, "/neko work")
        _say(old, "/neko cover")
        await retiring.settle()
        original = retiring.work
        monkeypatch.setattr(retiring, "_perform", slow_close)
        now[0] += 90
        runtime.retire(old.manager)
        await asyncio.wait_for(blocked.wait(), 2)
        _say(new, "/neko journal")
        _say(other, "/neko cover")
        await asyncio.wait_for(independent.settle(), 2)
        assert independent.work.kind == "cover"
        # A replacement can take input while only its artwork queue waits.
        assert successor.writing
        release.set()
        await asyncio.gather(old.aclose(), successor.settle())
        assert successor.work.kind == "journal" and successor.work.seconds == 0
        assert HobbyLedger(*successor.identity, create=False).read(original.id).seconds == 90
    finally:
        release.set()
        await asyncio.gather(old.aclose(), new.aclose(), other.aclose())


@contextmanager
def _locked_book(ledger, monkeypatch):
    """Exercise an actual SQLite timeout without waiting five seconds per attempt."""
    connect = sqlite3.connect

    def impatient(*args, **kwargs):
        return connect(*args, **{**kwargs, "timeout": 0.01})

    with monkeypatch.context() as patch, closing(connect(ledger.path)) as lock:
        patch.setattr(sqlite3, "connect", impatient)
        lock.execute("BEGIN IMMEDIATE")
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_opening_a_busy_draft_restarts_only_confirmed_work(desk, monkeypatch, cached):
    open_role, _, now, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    draft = ledger.visit(day[0], choice="cover")
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", (0.05, 0.1))
    try:
        if cached:
            _say(owner, "/neko desk")
            await studio.settle()
            assert studio._ledger is not None
        with _locked_book(ledger, monkeypatch):
            _say(owner, "/neko work")
            await asyncio.wait_for(asyncio.shield(studio._worker), 2)
            now[0] += 20
            assert studio.pending_seconds() == 0
        # Do not call settle or send another command to start the retry.
        await wait_until(lambda: not studio.writing, 2)
        assert studio.work and studio.work.id == draft.id
        assert studio._timer is not None and studio._since == 20
        now[0] += 900
        _say(owner, "/neko leisure")
        await studio.settle()
        assert ledger.read(draft.id).seconds == 900
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("after_refusal", ["continue", "leave", "switch"])
async def test_busy_open_survives_a_refused_text_pick_without_replaying_it(desk, monkeypatch, after_refusal):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", (0.2, 0.4))
    try:
        _say(owner, "/neko cover")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        original = book.read()
        with _locked_book(book, monkeypatch):
            _say(owner, "/neko work")
            await studio.wait_active_save()
            assert studio._retry is not None
            now[0] += 20
            refused = _say(owner, "/neko journal")
            await studio.wait_active_save()
            assert not studio.working and studio.pending_seconds() == 0
            now[0] += 90
        if after_refusal == "leave":
            _say(owner, "/neko leisure")
        elif after_refusal == "switch":
            _say(owner, "/neko journal")
        # No extra input, refresh or settle() to restart the original opening.
        await wait_until(lambda: not studio.writing, 2)
        if after_refusal == "leave":
            assert not studio.working and book.read() == original
        elif after_refusal == "switch":
            assert studio.working and book.read().kind == "journal"
            assert book.read(original.id).seconds == original.seconds
        else:
            assert studio.working and book.read() == original
            assert json.loads(refused())["studio"] == "unavailable"
            now[0] += 10
            _say(owner, "/neko leisure")
            await studio.settle()
            assert book.read().id == original.id and book.read().seconds == 10
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["leave", "switch", "close", "expired", "off", "replacement"])
async def test_busy_open_never_replays_an_obsolete_work_request(desk, monkeypatch, boundary):
    open_role, options, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", (1,))
    try:
        with _locked_book(ledger, monkeypatch):
            _say(owner, "/neko focus" if boundary == "expired" else "/neko work")
            if boundary == "expired":
                await studio.desk._pending
            await asyncio.shield(studio._worker)
            assert studio._retry is not None
        if boundary == "leave":
            _say(owner, "/neko leisure")
        elif boundary == "switch":
            _say(owner, "/neko journal")
        elif boundary == "expired":
            now[0] = 1501
        elif boundary == "off":
            options["companionHobbies"] = False
        elif boundary == "replacement":
            owner.manager._role_runtime = object()
        else:
            await owner.aclose()
        await studio.settle()
        assert studio._retry is None
        if boundary == "switch":
            assert studio.work.kind == "journal" and len(ledger.shelf()) == 1
        else:
            assert ledger.read() is None and studio.pending_seconds() == 0
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_leaving_work_while_retry_is_reading_settings_drops_the_open(desk, monkeypatch):
    open_role, _, _, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    reading, release = asyncio.Event(), asyncio.Event()

    async def delayed_settings(_):
        reading.set()
        await release.wait()
        return True

    try:
        with _locked_book(ledger, monkeypatch):
            _say(owner, "/neko work")
            await asyncio.shield(studio._worker)
        monkeypatch.setattr(install_work, "selected", delayed_settings)
        studio._retry._run()
        await asyncio.wait_for(reading.wait(), 2)
        _say(owner, "/neko leisure")
        release.set()
        await studio.settle()
        assert ledger.read() is None
    finally:
        release.set()
        await owner.aclose()


def _handoff_controller(owner, boundary):
    if boundary == "window":
        owner.manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    else:
        assert boundary == "renewed"
        owner.manager.websocket._neko_action_scope = "renewed"


@contextmanager
def _waiting_writer(ledger, monkeypatch):
    connect = sqlite3.connect
    waiting = asyncio.Event()
    loop = asyncio.get_running_loop()

    def traced(path, **kwargs):
        db = connect(path, **kwargs)
        if str(path).endswith("?mode=rw"):
            def notify(sql):
                if sql == "BEGIN IMMEDIATE":
                    loop.call_soon_threadsafe(waiting.set)
            db.set_trace_callback(notify)
        return db

    with monkeypatch.context() as patch, closing(connect(ledger.path)) as lock:
        patch.setattr(sqlite3, "connect", traced)
        lock.execute("BEGIN IMMEDIATE")
        yield waiting


@contextmanager
def _before_studio_refresh(monkeypatch):
    """Pause the worker after its transaction, before the click gets a receipt."""
    loop = asyncio.get_running_loop()
    committed, resume = asyncio.Event(), Event()
    snapshot = HobbyLedger.snapshot

    def paused(ledger, **kwargs):
        loop.call_soon_threadsafe(committed.set)
        if not resume.wait(5):
            raise TimeoutError("studio refresh was not released")
        return snapshot(ledger, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(HobbyLedger, "snapshot", paused)
        try:
            yield committed
        finally:
            resume.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["window", "renewed"])
async def test_committed_preference_survives_controller_handoff(desk, monkeypatch, boundary):
    open_role, *_ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        _say(owner, "以后的歌单封面用薄荷绿吧")
        await studio.settle()
        with _before_studio_refresh(monkeypatch) as committed:
            answer = asyncio.create_task(_answer(owner))
            await asyncio.wait_for(committed.wait(), 3)
            assert ledger.preferences() == {"palette": "mint"} and not answer.done()
            _handoff_controller(owner, boundary)
        assert await answer == "applied"
        assert ledger.preferences() == {"palette": "mint"}
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("boundary", ["session", "reload", "off", "new_input", "window", "renewed"])
async def test_preference_rechecks_session_under_the_writer_lock(desk, monkeypatch, explicit, boundary):
    open_role, _, _, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    answer = None
    try:
        assert ledger.prefer("palette", "blue")
        draft = ledger.visit(day[0], choice="cover")
        draft = ledger.advance(draft.id, seconds=900, event_id=draft.id, selection=draft.selection)
        _say(owner, "/neko desk")  # Open the book before blocking the preference transaction.
        await studio.settle()
        if not explicit:
            _say(owner, "以后的歌单封面用薄荷绿吧")
            await studio.settle()
        with _waiting_writer(ledger, monkeypatch) as waiting:
            if explicit:
                _say(owner, "/neko prefer palette mint")
            else:
                assert action_confirm.pending(owner)
                answer = asyncio.create_task(_answer(owner))
            await asyncio.wait_for(waiting.wait(), 2)
            if boundary == "session":
                owner.manager.session = object()
            elif boundary == "reload":
                owner.manager._reload_generation = owner.reload_generation + 1
            elif boundary == "off":
                monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
            elif boundary == "new_input":
                runtime.interrupt(owner.manager)
            else:
                _handoff_controller(owner, boundary)
        await studio.settle()
        applied = boundary == "new_input" or (explicit and boundary in ("window", "renewed"))
        assert ledger.preferences() == {"palette": "mint" if applied else "blue"}
        assert (ledger.read().content != draft.content) is applied
        if answer is not None:
            assert await answer == ("applied" if applied else "not_taken")
    finally:
        if answer is not None:
            await asyncio.gather(answer, return_exceptions=True)
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["leave", "expire", "focus"])
async def test_automatic_open_checks_the_intent_inside_the_transaction(desk, monkeypatch, action):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    try:
        _say(owner, "/neko desk")
        await studio.settle()
        with _waiting_writer(ledger, monkeypatch) as waiting:
            _say(owner, "/neko work")
            await asyncio.wait_for(waiting.wait(), 2)
            now[0] += 2
            if action == "leave":
                _say(owner, "/neko leisure")
            else:
                _say(owner, "/neko focus")
                await studio.desk._pending
                if action == "expire":
                    now[0] += 1501
        await studio.settle()
        if action == "focus":
            assert ledger.read().seconds == studio.pending_seconds() == 0
            now[0] += 10
            _say(owner, "/neko leisure")
            await studio.settle()
            assert ledger.read().seconds == 10
        else:
            assert ledger.read() is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_explicit_work_wakes_the_stalled_open_without_duplicate_visits(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)
    visits = []
    visit = HobbyLedger.visit

    def record(self, *args, **kwargs):
        visits.append(1)
        return visit(self, *args, **kwargs)

    monkeypatch.setattr(HobbyLedger, "visit", record)
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", ())
    try:
        with _locked_book(ledger, monkeypatch):
            _say(owner, "/neko work")
            await asyncio.shield(studio._worker)
        now[0] += 12
        _say(owner, "/neko work")
        _say(owner, "/neko work")
        assert studio._worker is not None and studio.pending_seconds() == 0
        await asyncio.shield(studio._worker)
        assert len(visits) == 1 and studio._since == 12
        now[0] += 10
        _say(owner, "/neko leisure")
        await studio.settle()
        assert ledger.read().seconds == 10
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error", "stale"])
async def test_work_reopens_after_a_rejected_credit_without_replaying_it(desk, monkeypatch, failure):
    open_role, _, now, day = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity)

    def fail(*args, **kwargs):
        raise OSError("temporary storage error")

    try:
        _say(owner, "/neko work")
        await studio.settle()
        first = studio.work
        with monkeypatch.context() as fault:
            if failure == "error":
                fault.setattr(HobbyLedger, "advance_interval", fail)
                target = first
            else:
                other = "cover" if first.kind == "journal" else "journal"
                target = ledger.visit(day[0], choice=other)
            now[0] += 90
            studio._timer._run()
            await studio.settle()
        assert studio.work is None and studio._timer is studio._retry is None
        now[0] += 60
        _say(owner, "/neko work")
        await studio.settle()
        assert studio.work.id == target.id and studio.work.seconds == 0
        now[0] += 10
        _say(owner, "/neko leisure")
        await studio.settle()
        assert ledger.read(target.id).seconds == 10
        if failure == "stale":
            assert ledger.read(first.id).seconds == 0
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("next_step", ["read", "choose", "handoff", "closed", "reselected", "card"])
async def test_credit_survives_a_busy_ledger_once_on_the_original_draft(desk, monkeypatch, next_step):
    open_role, _, now, _ = desk
    owner, life = open_role()
    replacement = None
    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await life.settle()
        ledger = HobbyLedger(*life.identity, create=False)
        original = life.work
        advance = HobbyLedger.advance_interval
        attempts = []

        def record(self, work_id, **kwargs):
            attempts.append((work_id, kwargs["event_id"]))
            return advance(self, work_id, **kwargs)

        monkeypatch.setattr(HobbyLedger, "advance_interval", record)
        with _locked_book(ledger, monkeypatch):
            now[0] += 90
            life._timer._run()
            await asyncio.wait_for(life.settle(), 2)
            assert attempts and ledger.read(original.id).seconds == 0
            assert life.pending_seconds() == 90
            assert life._retry is not None
            if next_step in ("closed", "reselected"):
                delayed = life._retry
                await asyncio.wait_for(owner.aclose(), 2)
                assert delayed.cancelled() and life._retry is None
            if next_step == "card":
                await asyncio.wait_for(_show(owner, "/neko show"), 2)
                owner.manager.send_status.assert_awaited_once()
        if next_step == "closed":
            # An identical UID in a different data root cannot consume the handoff.
            other, independent = open_role(root=life.identity[0].parent / "other")
            try:
                _say(other, "/neko cover")
                await independent.settle()
                assert independent.work.seconds == 0
            finally:
                await other.aclose()
            assert ledger.read(original.id).seconds == 0
        if next_step == "reselected":
            ledger.visit(life.today(), choice="journal")
            current = ledger.visit(life.today(), choice="cover")
            assert current.id == original.id and current.selection != original.selection
        if next_step in ("handoff", "closed", "reselected"):
            runtime.retire(owner.manager)
            replacement, life = open_role()
            _say(replacement, "/neko journal")
            await owner.aclose()
        else:
            _say(owner, "/neko desk" if next_step in ("read", "card") else "/neko journal")
        await life.settle()
        await life.settle()
        assert len(attempts) >= 2 and len(set(attempts)) == 1
        assert ledger.read(original.id).seconds == (0 if next_step == "reselected" else 90)
        assert life.identity not in install_life._WRITERS
        if next_step in ("read", "card"):
            assert life.work.seconds == 90 and life._timer is not None
        else:
            assert life.work.kind == "journal" and life.work.seconds == 0
    finally:
        if replacement is not None:
            await replacement.aclose()
        await owner.aclose()



@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
async def test_busy_handoff_counts_resumed_time_only_until_an_uncommitted_switch(desk, monkeypatch, switch):
    open_role, _, now, _ = desk
    old, life = open_role()
    new, successor = open_role()
    try:
        _say(old, "/neko work")
        _say(old, "/neko cover")
        await life.settle()
        ledger = HobbyLedger(*life.identity, create=False)
        original = life.work
        with _locked_book(ledger, monkeypatch):
            now[0] += 90
            _say(old, "/neko leisure")
            now[0] += 300
            _say(old, "/neko work")
            now[0] += 10
            if switch:
                _say(old, "/neko journal")
            now[0] += 10
            await old.aclose()
        _say(new, "/neko desk")
        await successor.settle()
        assert successor.work.id == original.id
        assert ledger.read(original.id).seconds == (100 if switch else 110)
        assert successor.pending_seconds() == 0
    finally:
        await asyncio.gather(old.aclose(), new.aclose())


@pytest.mark.asyncio
async def test_unlock_after_leaving_work_drains_commands_without_another_input(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, life = open_role()
    monkeypatch.setattr(install_life, "_BUSY_RETRIES", (0.02, 0.04))
    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await life.settle()
        ledger = HobbyLedger(*life.identity, create=False)
        original = life.work

        with _locked_book(ledger, monkeypatch):
            now[0] += 90
            _say(owner, "/neko leisure")
            _say(owner, "/neko journal")
            _say(owner, "/neko prefer palette mint")
            await asyncio.wait_for(asyncio.shield(life._worker), 2)
            assert life.pending_seconds() == 90 and life._timer is None
            assert ledger.read(original.id).seconds == 0
        # No settle(), new input, or work heartbeat to restart the queue.
        now[0] += 300
        await wait_until(lambda: not life.writing, 2)
        assert ledger.read(original.id).seconds == 90
        assert life.work.kind == "journal" and life.work.seconds == 0
        assert ledger.preferences()["palette"] == "mint"
        assert life.pending_seconds() == 0 and life._since is life._timer is life._retry is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("compare", [False, True])
async def test_stalled_credit_stops_retrying_and_user_input_can_resume_it(desk, monkeypatch, compare):
    open_role, _, now, _ = desk
    owner, life = open_role()
    advance = HobbyLedger.advance_interval
    attempts = []
    stalled = True

    def blocked(self, work_id, **kwargs):
        attempts.append(kwargs["event_id"])
        if stalled:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return advance(self, work_id, **kwargs)

    monkeypatch.setattr(install_life, "_BUSY_RETRIES", (0.01, 0.02))
    monkeypatch.setattr(HobbyLedger, "advance_interval", blocked)
    try:
        _say(owner, "/neko work")
        await life.settle()
        now[0] += 90
        _say(owner, "/neko leisure")
        read = _say(owner, "/neko prefer palette mint")
        if compare:
            read = _say(owner, "你最近画完的两张歌单封面配色一样吗？")
            assert json.loads(read()) == {"completed_works": {"status": "pending"}}
        await wait_until(lambda: life._worker is None and life._retry is None, 2)
        assert len(attempts) == 3 and len(set(attempts)) == 1
        expected = {"completed_works": {"status": "unavailable"}} if compare else {"studio": "unavailable"}
        assert json.loads(read()) == expected
        assert life.pending_seconds() == 90
        stalled = False
        _say(owner, "/neko desk")
        await life.settle()
        assert life.work.seconds == 90 and life._prefs["palette"] == "mint"
        assert len(attempts) == 4 and len(set(attempts)) == 1
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
async def test_pending_manual_choice_keeps_the_old_clock_stopped_across_focus(desk, monkeypatch, switch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    waiting, release = asyncio.Event(), asyncio.Event()
    perform = studio._perform

    async def delayed_choice(change):
        if change.command == "choose_journal":
            waiting.set()
            await release.wait()
        await perform(change)

    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await studio.settle()
        cover = studio.work
        now[0] = 10
        if switch:
            monkeypatch.setattr(studio, "_perform", delayed_choice)
            _say(owner, "/neko journal")
            await asyncio.wait_for(waiting.wait(), 2)
        _say(owner, "/neko focus")
        await studio.desk._pending
        now[0] += 5
        if switch:
            assert studio.pending_seconds() == 0
        studio.desk.control("pause")
        now[0] += 10
        studio.desk.control("resume")
        now[0] += 2
        if switch:
            assert studio.pending_seconds() == 0
        release.set()
        await studio.settle()
        assert studio.work and studio.work.kind == ("journal" if switch else "cover")
        now[0] += 12
        _say(owner, "/neko leisure")
        await studio.settle()
        book = HobbyLedger(*studio.identity, create=False)
        assert book.read(cover.id).seconds == (10 if switch else 29)
        assert book.read().seconds == (12 if switch else 29)
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.asyncio
async def test_late_credit_cannot_clear_a_newly_confirmed_selection(desk):
    open_role, _, now, day = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await studio.settle()
        cover = studio.work
        book = HobbyLedger(*studio.identity)
        journal = book.visit(day[0], choice="journal")
        # The read will confirm the new selection before the old heartbeat is handled.
        _say(owner, "/neko desk")
        now[0] = 90
        studio._timer._run()
        await studio.settle()
        assert studio.work and studio.work.id == journal.id
        now[0] += 10
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read(cover.id).seconds == 0
        assert book.read(journal.id).seconds == 10
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [2695, 2600])
async def test_quick_reentry_never_credits_an_unconfirmed_second_draft(desk, monkeypatch, seconds):
    open_role, _, now, day = desk
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    journal = book.visit(day[0], choice="journal")
    cover = book.visit(day[0], choice="cover")
    book.advance(cover.id, seconds=seconds, event_id="seed")
    waiting, release = asyncio.Event(), asyncio.Event()
    perform = studio._perform

    async def delay_reentry(change):
        if change.command == "visit":
            waiting.set()
            await release.wait()
        await perform(change)

    try:
        _say(owner, "/neko work")
        await studio.settle()
        monkeypatch.setattr(studio, "_perform", delay_reentry)
        now[0] = 10
        _say(owner, "/neko leisure")
        _say(owner, "/neko work")
        await asyncio.wait_for(waiting.wait(), 2)
        now[0] = 12
        _say(owner, "/neko focus")
        await studio.desk._pending
        release.set()
        await studio.settle()
        assert studio.work.seconds == (0 if seconds == 2695 else 2612)
        now[0] = 22
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read(cover.id).seconds == (2700 if seconds == 2695 else 2622)
        assert book.read(journal.id).seconds == (10 if seconds == 2695 else 0)
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("source", ["snapshot", "settings"])
async def test_read_failure_hides_the_view_but_preserves_same_draft_time(desk, monkeypatch, switch, source):
    open_role, _, now, day = desk
    owner, studio = open_role()

    def unavailable(*args, **kwargs):
        raise OSError("read unavailable")

    try:
        _say(owner, "/neko work")
        await studio.settle()
        first = studio.work
        book = HobbyLedger(*studio.identity)
        now[0] = 20
        with monkeypatch.context() as failure:
            if source == "settings":
                failure.setattr(install_work, "selected", AsyncMock(return_value=None))
            else:
                failure.setattr(HobbyLedger, "snapshot", unavailable)
            read = _say(owner, "/neko desk")
            await studio.settle()
            assert json.loads(read()) == {"studio": "unavailable"}
        now[0] = 30
        if switch:
            book.visit(day[0], choice="cover" if first.kind == "journal" else "journal")
        _say(owner, "/neko desk")
        await studio.settle()
        now[0] = 40
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read().seconds == (10 if switch else 40)
        assert book.read(first.id).seconds == (0 if switch else 40)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_confirmed_draft_keeps_time_while_card_is_in_flight(desk):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    waiting, release = asyncio.Event(), asyncio.Event()

    async def delayed_send(*args, **kwargs):
        waiting.set()
        await release.wait()
        return True

    owner.manager.render_chat_blocks = delayed_send
    try:
        _say(owner, "/neko work")
        runtime.interrupt(owner.manager)
        assert await install_life.try_local_read(owner, "/neko show book")
        await asyncio.wait_for(waiting.wait(), 2)
        draft = studio.work
        now[0] += 10
        _say(owner, "/neko leisure")
        release.set()
        await studio.settle()
        assert HobbyLedger(*studio.identity, create=False).read(draft.id).seconds == 10
    finally:
        release.set()
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", ["same", "disabled", "changed"])
async def test_credit_waits_for_readable_settings_before_its_first_write(desk, monkeypatch, resume):
    from utils import preferences

    open_role, options, now, day = desk
    owner, studio = open_role()
    try:
        _say(owner, "/neko work")
        await studio.settle()
        draft = studio.work
        book = HobbyLedger(*studio.identity, create=False)
        now[0] = 90
        with monkeypatch.context() as fault:
            fault.setattr(preferences, "aload_global_conversation_settings", AsyncMock(side_effect=OSError()))
            studio._timer._run()
            await asyncio.shield(studio._worker)
            assert studio._retry is not None and studio.pending_seconds() == 90
            interval = studio._queue[0]
            assert interval.credit_for == (draft.id, draft.selection, 0)
            assert book.read().seconds == 0
        if resume == "disabled":
            options["companionHobbies"] = False
        elif resume == "changed":
            book.visit(day[0], choice="cover" if draft.kind == "journal" else "journal")

        studio._retry._run()
        await asyncio.shield(studio._worker)
        assert book.read(draft.id).seconds == (90 if resume == "same" else 0)
        assert not studio.writing and studio._retry is None
        if resume == "same":
            # Using the original receipt again must not grant another interval.
            assert book.advance(draft.id, seconds=90, event_id=interval.event_id).seconds == 90
            now[0] = 120
            _say(owner, "/neko desk")
            await studio.settle()
            now[0] = 130
            _say(owner, "/neko leisure")
            await studio.settle()
            assert book.read().seconds == 130
        else:
            assert book.read().seconds == 0 and studio._timer is None
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", [False, True])
async def test_committed_credit_owns_the_clock_even_if_view_refresh_fails(desk, monkeypatch, finish):
    open_role, _, now, day = desk
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    draft = book.visit(day[0], choice="cover")
    if finish:
        book.advance(draft.id, seconds=2695, event_id="seed")

    refreshed = []

    def unavailable(*args, **kwargs):
        refreshed.append(book.read().seconds)
        raise OSError("view unavailable after commit")

    try:
        _say(owner, "/neko work")
        await studio.settle()
        now[0] = 90
        with monkeypatch.context() as fault:
            fault.setattr(HobbyLedger, "snapshot", unavailable)
            studio._timer._run()
            await studio.settle()
        assert refreshed == [2700 if finish else 90]
        assert studio.work is None and studio.settled_draft() is None
        assert not studio.writing and studio._retry is None
        assert (studio._timer is None) == finish
        now[0] = 120
        _say(owner, "/neko desk")
        await studio.settle()
        now[0] = 130
        _say(owner, "/neko leisure")
        await studio.settle()
        assert book.read().seconds == (2700 if finish else 130)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/neko prefer palette orange", "/neko cover blue"])
@pytest.mark.parametrize("committed", [False, True])
async def test_preference_failure_neither_stops_the_draft_clock_nor_replays_the_edit(
    desk, monkeypatch, command, committed,
):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    calls = []
    prefer = HobbyLedger.prefer

    def write(ledger, *args, **kwargs):
        calls.append(args)
        if not committed:
            raise install_life.LedgerBusy()
        return prefer(ledger, *args, **kwargs)

    def unreadable(*args, **kwargs):
        raise OSError("view unavailable")

    try:
        _say(owner, "/neko work")
        await studio.settle()
        draft = studio.work
        now[0] = 30
        with monkeypatch.context() as fault:
            fault.setattr(HobbyLedger, "prefer", write)
            if committed:
                fault.setattr(HobbyLedger, "snapshot", unreadable)
            result = _say(owner, command)
            await studio.settle()
            assert json.loads(result()) == {"studio": "unavailable"}
        assert studio._timer is not None and studio._retry is None
        now[0] += 30
        _say(owner, "/neko leisure")
        await studio.settle()
        assert len(calls) == 1
        key, value = calls[0]
        assert book.preferences().get(key) == (value if committed else None)
        assert book.read(draft.id).seconds == 60
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_busy_manual_choice_continues_only_the_confirmed_draft_after_the_refusal(desk, monkeypatch):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    book = HobbyLedger(*studio.identity)
    attempts = []

    def busy(*args, **kwargs):
        attempts.append(kwargs["choice"])
        now[0] += 5
        raise install_life.LedgerBusy()

    try:
        _say(owner, "/neko work")
        _say(owner, "/neko cover")
        await studio.settle()
        original = studio.work
        now[0] = 10
        with monkeypatch.context() as fault:
            fault.setattr(HobbyLedger, "visit", busy)
            result = _say(owner, "/neko journal")
            await studio.settle()
            assert json.loads(result()) == {"studio": "unavailable"}
        assert studio._since == 15 and studio._retry is None
        now[0] += 30
        _say(owner, "/neko leisure")
        await studio.settle()
        assert attempts == ["journal"]
        assert book.read().id == original.id and book.read().seconds == 40
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_switch_on_last_credit_keeps_the_new_artwork_running(desk):
    open_role, _, now, _ = desk
    owner, life = open_role()
    _say(owner, "/neko work")
    _say(owner, "/neko cover")
    await life.settle()
    first = life.work
    now[0] += 2700
    _say(owner, "/neko journal")
    await life.settle()
    assert life.work.kind == "journal" and life.work.seconds == 0
    assert life._timer is not None and not life._timer.cancelled()
    now[0] += 90
    life._timer._run()
    await life.settle()
    assert life.work.seconds == 90
    old = HobbyLedger(*life.identity, create=False).read(first.id)
    assert old.complete and old.seconds == 2700
    await owner.aclose()


@pytest.mark.asyncio
async def test_stage_edits_follow_the_same_writer_and_recheck_the_target(desk):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    _say(owner, "/neko work")
    await studio.settle()
    draft = studio.work

    def adopt(book, current, authorized):
        return book.change_stage_goal(current.goal, cancel=False, authorized=authorized)

    def allocate(book, current, authorized):
        return book.change_stage_budget(current.budget, minutes=10, authorized=authorized)

    assert await studio.update_stage(draft, adopt)
    adopted = studio.work
    assert adopted.goal.pending and adopted.budget.minutes is None
    assert not await studio.update_stage(draft, adopt)
    now[0] += 40
    _say(owner, "/neko leisure")
    assert await studio.update_stage(adopted, allocate)
    assert studio.work.seconds == 40 and studio.work.budget.baseline_s == 40
    assert studio.work.budget.minutes == 10
    assert not await studio.update_stage(adopted, allocate)
    first = studio.work
    _say(owner, "/neko cover" if first.kind == "journal" else "/neko journal")
    assert not await studio.update_stage(first, allocate)
    assert studio.work.id != first.id and studio.work.budget is None
    await owner.aclose()
    assert not await studio.update_stage(studio.work, adopt)
    assert HobbyLedger(*studio.identity, create=False).read().id == studio.work.id


@pytest.mark.asyncio
async def test_local_original_requests_claim_once_and_leave_questions_alone(desk):
    from main_logic.role_runtime import runtime

    open_role, settings, _, _ = desk
    owner, studio = open_role()
    card = owner.manager.render_chat_blocks
    for line in ("/neko show journal and explain", "你的兴趣册怎么样了", "/neko book", "/neko work"):
        runtime.interrupt(owner.manager)
        assert not await install_life.try_local_read(owner, line)
    assert not studio.writing and not card.await_count

    for line, expected in (
        ("给我看看你的兴趣册", "她的兴趣册"),
        ("/neko show journal", "她还没写完第一篇短篇。"),
        ("/neko show cover pair", "同类成品还不足两件。"),
    ):
        runtime.interrupt(owner.manager)
        assert await install_life.try_local_read(owner, line)
        assert await install_life.try_local_read(owner, line)
        await studio.settle()
        assert expected in card.await_args.args[0][0]["text"]
    assert card.await_count == 3
    assert not HobbyLedger(*studio.identity, create=False).path.exists()

    settings["companionHobbies"] = False
    runtime.interrupt(owner.manager)
    assert not await install_life.try_local_read(owner, "/neko show")
    assert card.await_count == 3
    await owner.aclose()
    assert not await install_life.try_local_read(owner, "/neko show")


@pytest.mark.asyncio
async def test_studio_without_timer_still_creates_and_shows_a_local_original(desk, monkeypatch):
    from main_logic.role_runtime import runtime

    monkeypatch.setenv("NEKO_FOCUS_TIMER", "0")
    open_role, settings, now, _ = desk
    settings["companionHobbies"] = True
    owner, studio = open_role()
    _say(owner, "/neko work")
    await studio.settle()
    timer_request = _say(owner, "/neko focus")
    await studio.desk._pending
    assert json.loads(timer_request())["timer_request"] == "not_started"
    now[0] += 2700
    _say(owner, "/neko leisure")
    await studio.settle()
    assert studio.work.complete
    runtime.interrupt(owner.manager)
    assert await studio.try_local_read("/neko show " + studio.work.kind)
    await studio.settle()
    owner.manager.render_chat_blocks.assert_awaited_once()
    await owner.aclose()


@pytest.mark.asyncio
async def test_finished_card_is_not_rendered_in_a_replacement_session(desk, monkeypatch):
    from main_logic.role_runtime import runtime

    open_role, _, now, _ = desk
    owner, studio = open_role()
    owner.manager.session = object()
    _say(owner, "/neko work")
    _say(owner, "/neko journal")
    await studio.settle()
    now[0] += 2700
    _say(owner, "/neko leisure")
    await studio.settle()
    assert studio.work.complete
    read = studio._card
    loop = asyncio.get_running_loop()
    replacement = object()

    def switch_before_return(command):
        result = read(command)
        # Enqueue the replacement on the owner loop before this worker returns.
        loop.call_soon_threadsafe(setattr, owner.manager, "session", replacement)
        return result

    monkeypatch.setattr(studio, "_card", switch_before_return)
    runtime.interrupt(owner.manager)
    revision = owner.input_revision
    assert await install_life.try_local_read(owner, "/neko show journal")
    await studio.settle()
    assert owner.manager.session is replacement and owner.input_revision == revision
    owner.manager.render_chat_blocks.assert_not_awaited()

    monkeypatch.setattr(studio, "_card", read)
    runtime.interrupt(owner.manager)
    assert await install_life.try_local_read(owner, "/neko show journal")
    await studio.settle()
    owner.manager.render_chat_blocks.assert_awaited_once()
    assert owner.manager.render_chat_blocks.await_args.args[0][0]["text"] == studio.work.content
    await owner.aclose()
