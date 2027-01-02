"""The shelf uses settled drafts and the ordinary shared review service."""

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from datetime import date, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from weakref import ref

import pytest

from main_logic.hobby_ledger import Agenda, HobbyLedger, WorkInfo
from main_logic.role_runtime import expression, issues, life_planning, resources, runtime
from main_logic.role_runtime.life_planning import plan, refresh
from tests.support.loop_waits import wait_until
from tests.unit.test_dedicated_judgment import dedicated as dedicated
from tests.unit.test_installed_stage import work_clock as work_clock
from tests.unit.test_life_advice_progress import _hold_response
from tests.unit.test_life_journey import _action, _frames, _reserve_pair, window as window
from tests.unit.test_role_supervisor import collect, create as create, reply, say

pytestmark = pytest.mark.asyncio
THURSDAY = date(2026, 12, 24)
FRIDAY = THURSDAY + timedelta(days=1)


@pytest.fixture
def shelf(create, tmp_path, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(life_planning, "_changed", notify)

    def make(name="A", reasoner=reply):
        owner, host, reason = create(name, reasoner)
        owner.manager.session = object()
        owner.manager.websocket = SimpleNamespace(_neko_action_scope="page")
        ledger = HobbyLedger(tmp_path, owner.kernel.role_id)

        def draft(kind, seconds):
            work = ledger.visit(THURSDAY, choice=kind)
            saved = ledger.advance(work.id, seconds=seconds, event_id=kind)
            return WorkInfo(saved.id, saved.kind, saved.title, saved.seconds, saved.created)

        cover, story = draft("cover", 180), draft("journal", 810)
        studio = owner.attach("life", SimpleNamespace(owner=owner, writing=False, today=lambda: THURSDAY))
        studio.work = SimpleNamespace(id=story.id, selection=2)
        studio.agenda = Agenda(
            cover=cover, journal=story, naming_day=FRIDAY, naming_cover=cover, revision=1,
        )
        studio.settled_agenda = lambda *, allow_credit=False, allow_visit=False: studio.agenda
        return owner, host, reason, studio, notify

    return make


def change(studio, **fields):
    studio.agenda = replace(studio.agenda, **fields)
    refresh(studio.owner, source="specialist")


async def test_off_by_default_preserves_user_choice_and_only_uses_earned_time(shelf, monkeypatch):
    monkeypatch.delenv("NEKO_DELIBERATION")
    owner, host, reason, studio, _ = shelf()
    assert host is None
    local = dict(next="cover_layout", status="local", naming_day=FRIDAY.isoformat(),
                 cover_needed_s=720, journal_needed_s=90)
    assert plan(owner, request=True) == plan(owner) == local
    later = FRIDAY + timedelta(days=2)
    change(studio, naming_day=later, revision=2)
    assert plan(owner) == {**local, "next": "journal", "naming_day": later.isoformat()}
    studio.today = lambda: later
    assert plan(owner, request=True)["next"] == "name_together"
    assert studio.agenda.naming_day == later
    change(studio, naming_day=None, naming_cover=None, revision=3)
    assert plan(owner) is None
    reason.assert_not_called()


@pytest.mark.parametrize("case", ["due", "past", "final_layout", "other_cover", "one_draft", "no_scope"])
async def test_no_discretionary_choice_or_no_controller_never_submits(shelf, case):
    owner, host, reason, studio, _ = shelf()
    if case in ("due", "past"):
        studio.today = lambda: FRIDAY + timedelta(days=int(case == "past"))
    elif case == "final_layout":
        cover = replace(studio.agenda.cover, seconds=1840)
        change(studio, cover=cover, naming_cover=cover)
    elif case == "other_cover":
        change(studio, naming_cover=replace(studio.agenda.cover, id="earlier", seconds=2700))
    elif case == "one_draft":
        change(studio, journal=None)
    else:
        owner.manager.websocket = None
    result = plan(owner, request=True)
    if case in ("other_cover", "one_draft"):
        assert result is None
    else:
        assert result["status"] == "local"
        assert result["next"] == {"no_scope": "cover_layout", "final_layout": "journal"}.get(case, "name_together")
    await collect(host)
    reason.assert_not_called()


async def test_manual_only_one_shared_request_and_no_chat_or_voice_handoff(shelf):
    started, release = asyncio.Event(), asyncio.Event()

    async def reasoner(question, facts):
        started.set()
        await release.wait()
        return reply(question, facts)

    owner, host, reason, studio, notify = shelf(reasoner=reasoner)
    owner.manager.session = None
    original = studio.agenda
    for source in ("specialist", "brainstem"):
        refresh(owner, source=source)
    assert plan(owner)["status"] == "available"
    assert not host._tasks
    pending = plan(owner, request=True)
    assert pending["status"] == "pending" and pending["next"] == "cover_layout"
    reason.assert_not_called()
    for source in ("brainstem", "specialist"):
        refresh(owner, source=source)
    assert plan(owner, request=True) == pending
    item = host.active("life_plan")
    assert item.sources == {"expression", "specialist", "brainstem"}
    assert host.last is None and len(owner.kernel.list_sessions()) == 3
    await asyncio.wait_for(started.wait(), timeout=1)
    owner.manager.session = object()  # The first chat after opening the shelf.
    assert say(owner, "刚才的建议呢？") is None
    expression.observe_voice(owner.manager, "今天下雨了")
    await asyncio.sleep(0)
    assert plan(owner) == pending and not notify.called
    # A card reader can be in the studio queue without changing the agenda.
    studio.writing = True
    release.set()
    await collect(host)
    notify.assert_called_once_with(owner)
    studio.writing = False
    assert studio.agenda == original
    ready = plan(owner)
    assert ready["status"] == "ready" and ready["advice"]["suggestion"] == "Wait"
    assert plan(owner, request=True) == ready
    assert say(owner, "刚才的建议呢？") is None
    assert host.read(item)["suggestion"] == "Wait"
    reason.assert_awaited_once()
    _, facts = reason.await_args.args
    assert facts == {"joint_cover_naming_in_days": "1", "cover_to_next_stage_s": "720", "story_to_next_stage_s": "90"}
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1


@pytest.mark.parametrize("timing", ["pending", "ready"])
async def test_unobserved_first_session_cannot_give_its_shelf_review_to_the_second(shelf, timing):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(question, facts):
        started.set()
        await release.wait()
        return reply(question, facts)

    owner, host, reason, _, _ = shelf(reasoner=slow)
    manager = owner.manager
    manager.session = None
    manager._session_generation = 0
    assert plan(owner, request=True)["status"] == "pending"
    await asyncio.wait_for(started.wait(), 1)
    if timing == "ready":
        release.set()
        await collect(host)
        assert plan(owner)["status"] == "ready"

    # The first session can open and close between two shelf observations.
    # Shutdown detaches the client before notifying the role components.
    manager._session_generation += 1
    first = manager.session = object()
    manager.session = None
    runtime.session_ended(manager, first)
    manager._session_generation += 1
    manager.session = object()
    release.set()
    await collect(host)
    assert plan(owner)["status"] == "available"
    assert host.active("life_plan") is None
    reason.assert_awaited_once()

    # A delayed retirement from the old session must not cancel the new one.
    assert plan(owner, request=True)["status"] == "pending"
    runtime.session_ended(manager, first)
    await collect(host)
    assert plan(owner)["status"] == "ready"
    assert reason.await_count == 2


async def test_repeated_end_for_the_previous_generation_preserves_a_new_idle_request(shelf):
    owner, host, reason, _, _ = shelf()
    manager = owner.manager
    manager._session_generation = 3
    previous, manager.session = manager.session, None
    runtime.session_ended(manager, previous)
    assert plan(owner, request=True)["status"] == "pending"
    runtime.session_ended(manager, previous)
    manager._session_generation += 1
    manager.session = object()
    await collect(host)
    assert plan(owner)["status"] == "ready"
    reason.assert_awaited_once()


async def test_idle_shelf_cannot_bind_after_two_starts_without_an_end_callback(shelf):
    owner, host, reason, _, _ = shelf()
    manager = owner.manager
    manager.session = None
    manager._session_generation = 4
    plan(owner, request=True)
    await collect(host)
    manager._session_generation += 2
    manager.session = object()
    assert plan(owner)["status"] == "available"
    reason.assert_awaited_once()


async def test_first_chat_scope_does_not_retain_the_retired_client_or_follow_another_role(shelf):
    class Client:
        pass

    owner, _, _, _, _ = shelf()
    other, _, _, _, _ = shelf("B")
    owner.manager.session = other.manager.session = None
    first = runtime.FirstSessionScope(owner)
    assert not first.current(other, other.input_revision, other.reload_generation)
    assert first.current(owner, owner.input_revision, owner.reload_generation)
    client = owner.manager.session = Client()
    reference = ref(client)
    assert first.current(owner, owner.input_revision, owner.reload_generation)
    owner.manager.session = None
    runtime.session_ended(owner.manager, client)
    del client
    assert reference() is None
    assert not first.current(owner, owner.input_revision, owner.reload_generation)


async def test_replacement_and_predecessor_can_retire_in_the_same_start_generation(shelf, monkeypatch):
    from tests.unit.session_handoff_harness import ProviderClient, drain_manager, make_full_manager

    with monkeypatch.context() as setup:
        setup.setattr(runtime, "_identity", lambda manager: None)
        manager, _, clients = await make_full_manager(monkeypatch)
    owner, host, reason, _, _ = shelf()
    manager.name = owner.kernel.role_id
    manager.websocket._neko_action_scope = "page"
    manager._role_runtime = owner
    owner.manager = manager
    previous, replacement = ProviderClient(), ProviderClient()
    manager.session = previous
    manager.is_active = True
    deadline = asyncio.get_running_loop().time() + 10
    operation, token = manager._claim_start_operation(
        manager.websocket, "replace", "text", deadline, advance_generation=False,
    )
    try:
        # start_session claims the successor generation before retiring the
        # old client. The shelf is usable while the new client is connecting.
        await manager._wait_session_handoff(deadline)
        manager._session_generation = operation.generation
        await manager._start_session_retire_previous()
        assert manager.session is None
        assert plan(owner, request=True)["status"] == "pending"
        await collect(host)
        assert plan(owner)["status"] == "ready"
        manager.session = replacement
        manager.is_active = True
    finally:
        manager._finish_start_operation(operation, token)
        await drain_manager(manager, clients)
    assert manager._session_generation == operation.generation
    assert manager.session is None and previous.closed.is_set() and replacement.closed.is_set()
    assert plan(owner)["status"] == "available"
    assert host.active("life_plan") is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("source", ["brainstem", "specialist"])
async def test_expiring_between_observation_and_merge_never_starts_another_request(shelf, monkeypatch, source):
    owner, host, reason, _, _ = shelf()
    plan(owner, request=True)
    await collect(host)
    item = host.active("life_plan")
    offer = host.offer

    def cross_deadline(issue, *, source):
        assert host.valid(item) and issue.matches(item.issue)
        item.issue = replace(item.issue, _start=item.issue._start - item.issue.ttl)
        assert item.issue.remaining() <= 0 < issue.remaining()
        return offer(issue, source=source)

    monkeypatch.setattr(host, "offer", cross_deadline)
    refresh(owner, source=source)
    assert item.status == "stale"
    refresh(owner, source=source)
    await collect(host)
    assert plan(owner)["status"] == "available" and host.active("life_plan") is None
    reason.assert_awaited_once()
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1


async def test_shelf_review_never_replaces_an_ongoing_chat_subject(shelf):
    owner, host, reason, _, _ = shelf()
    question = say(owner, "我还有5分钟就得走，一局要12分钟，还来得及吗？")
    chat = host.last
    await collect(host)
    assert "advice" in json.loads(question())
    plan(owner, request=True)
    await collect(host)
    assert host.last is chat and plan(owner)["status"] == "ready"
    follow = say(owner, "刚才的建议呢？")
    assert "joint_cover_naming_in_days" not in follow() and host.last is chat
    assert len(reason.await_args_list) == 2


@pytest.mark.parametrize("timing", ["pending", "ready"])
async def test_progress_keeps_original_review_and_deadline_without_rebuying_it(shelf, timing, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(question, facts):
        started.set()
        await release.wait()
        return reply(question, facts)

    owner, host, reason, studio, _ = shelf(reasoner=slow)
    initial = plan(owner, request=True)
    assert initial["journal_needed_s"] == 90
    await asyncio.wait_for(started.wait(), 1)
    if timing == "ready":
        release.set()
        await collect(host)
    item = host.active("life_plan")
    original, timer = item.issue, item.timer
    for seconds in (830, 860):
        change(studio, journal=replace(studio.agenda.journal, seconds=seconds))
        refresh(owner, source="brainstem")
        current = plan(owner)
        assert current["status"] == timing and current["journal_needed_s"] == 900 - seconds
        assert plan(owner, request=True) == current
        assert host.active("life_plan") is item and item.issue is original and item.timer is timer
    release.set()
    await collect(host)
    assert plan(owner)["status"] == "ready"
    assert reason.await_args.args[1]["story_to_next_stage_s"] == "90"
    assert {key: value for key, _, value in original.facts}["story_to_next_stage_s"] == "90"
    monkeypatch.setattr(issues, "monotonic", lambda: original._start + 120)
    assert plan(owner)["status"] == "available"
    assert host.active("life_plan") is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("case", [
    "move", "cancel_rebook", "day", "reload", "session", "socket", "stage", "selection",
    "draft", "priority", "rollback", "disable",
])
async def test_old_review_cannot_follow_a_new_target_or_controller(shelf, monkeypatch, case):
    owner, host, reason, studio, _ = shelf()
    if case == "priority":
        cover = replace(studio.agenda.cover, seconds=840)
        change(studio, cover=cover, naming_cover=cover, naming_day=FRIDAY + timedelta(days=1))
    plan(owner, request=True)
    await collect(host)
    assert plan(owner)["status"] == "ready"
    item = host.active("life_plan")
    if case == "move":
        change(studio, naming_day=FRIDAY + timedelta(days=3), revision=2)
    elif case == "cancel_rebook":
        # Same visible date, different commitment, even without an intervening read.
        change(studio, revision=3)
    elif case == "day":
        studio.today = lambda: FRIDAY
    elif case == "reload":
        owner.manager._reload_generation = 1
    elif case == "session":
        owner.manager.session = object()
    elif case == "socket":
        owner.manager.websocket = SimpleNamespace(_neko_action_scope="page")
    elif case == "stage":
        change(studio, journal=replace(studio.agenda.journal, seconds=900))
    elif case == "selection":
        studio.work.selection += 2  # Switch away and back to the original draft.
    elif case == "draft":
        change(studio, journal=replace(studio.agenda.journal, id="another-draft"))
    elif case == "priority":
        assert plan(owner)["next"] == "cover_layout"
        change(studio, journal=replace(studio.agenda.journal, seconds=870))
        assert plan(owner)["next"] == "journal"
    elif case == "rollback":
        change(studio, journal=replace(studio.agenda.journal, seconds=830))
        assert host.active("life_plan") is item
        change(studio, journal=replace(studio.agenda.journal, seconds=820))
    else:
        monkeypatch.setenv("NEKO_DELIBERATION", "0")
    refresh(owner, source="brainstem")
    assert item.status == "stale"
    assert "advice" not in plan(owner) and host.read(item) is None
    assert len(owner.kernel.list_sessions()) == 1
    reason.assert_awaited_once()


async def test_late_result_cannot_override_cancelled_plan_or_another_role(shelf):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(question, facts):
        started.set()
        # Simulate a provider that returns a late result despite cancellation.
        with suppress(asyncio.CancelledError):
            await release.wait()
        return reply(question, facts)

    owner, host, reason, studio, _ = shelf(reasoner=slow)
    other, _, untouched, _, _ = shelf("B")
    plan(owner, request=True)
    await asyncio.wait_for(started.wait(), timeout=1)
    change(studio, naming_day=None, naming_cover=None, revision=2)
    release.set()
    await collect(host)
    assert plan(owner) is None and plan(other)["status"] == "available"
    assert host.active("life_plan") is None
    reason.assert_awaited_once()
    untouched.assert_not_called()


@pytest.mark.parametrize("state", ["pending", "ready", "budget"])
async def test_last_two_shelf_slots_never_block_a_foreground_query(shelf, monkeypatch, state):
    from main_logic.role_runtime import execution

    monkeypatch.setattr(runtime, "SessionKernel", partial(runtime.SessionKernel, max_active=3))
    started, release = asyncio.Event(), asyncio.Event()

    async def respond(question, facts):
        started.set()
        if state == "pending":
            await release.wait()
        return reply(question, facts)

    owner, host, reason, _, _ = shelf(reasoner=respond)
    if state == "budget":
        host._service._max_calls = 0
    assert plan(owner, request=True)["status"] == "pending"
    if state == "pending":
        await asyncio.wait_for(started.wait(), 1)
    else:
        await collect(host)
    assert say(owner, "hello") is None
    assert plan(owner)["status"] == ("local" if state == "budget" else state)
    with execution._QUERY.work(owner) as query:
        assert owner.kernel.query(query).status == "active"
        # Watchers release the sibling too, even if nobody reopens the shelf.
        await asyncio.sleep(0)
        assert {row.kind for row in owner.kernel.list_sessions()} == {"expression", "task_query"}
    release.set()
    await collect(host)
    assert [row.kind for row in owner.kernel.list_sessions()] == ["expression"]
    assert "advice" not in plan(owner)
    assert reason.await_count == int(state != "budget")


@pytest.mark.parametrize("limits", [{"max_active": 3}, {"max_sessions": 3}])
async def test_temporary_fork_pressure_does_not_hide_the_manual_retry(shelf, monkeypatch, limits):
    from tests.unit.test_role_supervisor import game

    monkeypatch.setattr(runtime, "SessionKernel", partial(runtime.SessionKernel, **limits))
    owner, host, reason, _, _ = shelf()
    kernel = owner.kernel
    with kernel.scoped_fork(owner.root, "other", permissions={"publish"}, priority=80):
        # Existing consumers never need to catch a capacity exception.
        assert host.offer(game(), source="expression") is None
        assert host.offer(game(), source="specialist", raise_on_busy=True) is None
        assert plan(owner, request=True)["status"] == "available"
        assert host.active("life_plan") is None and len(kernel.list_sessions()) == 2
    for source in ("brainstem", "specialist"):
        refresh(owner, source=source)
    assert plan(owner)["status"] == "available"
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 0
    reason.assert_not_called()
    assert plan(owner, request=True)["status"] == "pending"
    await collect(host)
    assert plan(owner, request=True)["status"] == "ready"
    reason.assert_awaited_once()


@pytest.mark.parametrize("limits", [{"max_active": 2}, {"max_sessions": 2}])
async def test_unsatisfiable_shelf_capacity_stays_local(shelf, monkeypatch, limits):
    monkeypatch.setattr(runtime, "SessionKernel", partial(runtime.SessionKernel, **limits))
    owner, host, reason, _, _ = shelf()
    assert plan(owner)["status"] == plan(owner, request=True)["status"] == "local"
    assert host.active("life_plan") is None
    reason.assert_not_called()


@pytest.mark.parametrize("failure", ["invalid_fork", "submit"])
async def test_only_a_temporary_fork_refusal_returns_a_retryable_frame(shelf, monkeypatch, failure):
    from main_logic.role_runtime.sessions import SessionBusy, SessionError

    owner, host, reason, _, _ = shelf()
    if failure == "invalid_fork":
        monkeypatch.setattr(owner.kernel, "fork_group", Mock(side_effect=SessionError("invalid session")))
    else:
        monkeypatch.setattr(host._service, "submit", Mock(side_effect=SessionBusy("after fork")))
    assert plan(owner, request=True)["status"] == "local"
    assert len(owner.kernel.list_sessions()) == 1
    reason.assert_not_called()


async def test_delayed_shelf_request_uses_the_original_click_deadline(shelf, monkeypatch):
    owner, host, reason, _, _ = shelf()
    first_click = issues.monotonic() - 1
    assert plan(owner, request=True, requested_at=first_click)["status"] == "pending"
    await collect(host)
    review = host.active("life_plan")
    assert review.issue._start == first_click
    assert plan(owner, request=True, requested_at=first_click + 1)["status"] == "ready"
    monkeypatch.setattr(issues, "monotonic", lambda: first_click + 120)
    assert plan(owner)["status"] == "available"
    assert plan(owner, request=True, requested_at=first_click)["status"] == "local"
    assert host.active("life_plan") is None
    reason.assert_awaited_once()


async def test_unstarted_busy_review_is_available_only_for_a_new_manual_request(shelf):
    owner, host, reason, _, _ = shelf()
    pool = resources.inference_budget
    with pool.attempt("B", "game") as game, pool.attempt("C", "watch_live") as viewing:
        assert game and viewing
        assert plan(owner, request=True)["status"] == "pending"
        await collect(host)
        blocked = host.active("life_plan")
        assert blocked.status == "busy"
        idle_views = [plan(owner)["status"]]
        assert pool.snapshot()["deliberation"]["attempts"] == 0

    for source in ("specialist", "brainstem"):
        refresh(owner, source=source)
        assert host.active("life_plan") is blocked
        idle_views.append(plan(owner)["status"])
    await collect(host)
    reason.assert_not_called()

    assert plan(owner, request=True)["status"] == "pending"
    assert idle_views == ["available"] * 3
    retry = host.active("life_plan")
    assert retry is not blocked
    timer = retry.timer
    assert plan(owner, request=True)["status"] == "pending"
    await collect(host)
    assert plan(owner, request=True)["status"] == "ready"
    assert host.active("life_plan") is retry and retry.timer is timer
    reason.assert_awaited_once()
    assert pool.snapshot()["deliberation"]["attempts"] == 1


@pytest.mark.parametrize("case", ["timeout", "bad_evidence", "budget"])
async def test_incomplete_or_unavailable_advice_preserves_the_local_answer(shelf, case):
    async def unavailable(question, facts):
        if case == "timeout":
            await asyncio.Event().wait()
        answer = json.loads(reply(question, facts))
        answer["depends_on"].pop()
        return json.dumps(answer)

    owner, host, reason, _, notify = shelf(reasoner=unavailable)
    if case == "timeout":
        host._service._timeout = 0.05
    if case == "budget":
        host._service._max_calls = 0
    local = plan(owner)
    assert plan(owner, request=True)["status"] == "pending"
    await collect(host)
    assert plan(owner) == plan(owner, request=True) == {**local, "status": "local"}
    await collect(host)
    assert [row.kind for row in owner.kernel.list_sessions()] == ["expression"]
    assert reason.await_count == int(case != "budget")
    notify.assert_called_once_with(owner)


@pytest.mark.parametrize("finish", ["keep", "stage", "expire", "choose"])
async def test_review_resolving_during_a_real_clock_save_is_only_shown_after_revalidation(
    create, tmp_path, monkeypatch, finish,
):
    from main_logic.role_runtime import install_life, install_work
    from main_logic.role_runtime.life_agenda import NamingEdit

    started, release = asyncio.Event(), asyncio.Event()
    writing, resume = asyncio.Event(), asyncio.Event()

    async def delayed(question, facts):
        started.set()
        await release.wait()
        return reply(question, facts)

    async def hold_write(feature):
        writing.set()
        await resume.wait()
        return True

    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    owner, host, reason = create(reasoner=delayed)
    owner.manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    owner.manager.websocket = SimpleNamespace(_neko_action_scope="page", send_json=AsyncMock())
    install_work.install(owner)
    install_life.install(owner)
    studio = owner.component("life")
    studio.today = lambda: THURSDAY
    studio.desk.clock = lambda: 0
    book = HobbyLedger(*studio.identity)
    cover = book.visit(THURSDAY, choice="cover")
    story = book.visit(THURSDAY, choice="journal")
    book.advance(story.id, seconds=810 if finish == "stage" else 400, event_id="earlier")
    assert studio.desk.select("work")
    await studio.settle()
    assert await studio.update_agenda(NamingEdit(cover.id, 0, FRIDAY), authorized=lambda: True)
    assert plan(owner, request=True)["status"] == "pending"
    await asyncio.wait_for(started.wait(), 1)
    item = host.active("life_plan")
    monkeypatch.setattr(install_work, "selected", hold_write)
    studio.desk.clock = lambda: 90
    studio._timer._run()
    await asyncio.wait_for(writing.wait(), 1)
    try:
        assert studio.settled_agenda() is None and plan(owner) is None
        if finish == "choose":
            choice = asyncio.create_task(studio.choose("cover", authorized=lambda: True))
            await asyncio.sleep(0)
            assert studio.settled_agenda(allow_credit=True) is None
        release.set()
        await collect(host)
        assert plan(owner) is None
        if finish == "expire":
            monkeypatch.setattr(issues, "monotonic", lambda: item.issue._start + 120)
            item.timer._run()
    finally:
        resume.set()
        await studio.settle()
    if finish == "choose":
        assert await choice
    current = plan(owner)
    if finish == "keep":
        assert current["status"] == "ready" and current["journal_needed_s"] == 410
        assert reason.await_args.args[1]["story_to_next_stage_s"] == "500"
    else:
        assert current["status"] == "available" and host.read(item) is None
    reason.assert_awaited_once()


@pytest.mark.parametrize("outcome", ["same", "switch", "postpone", "controller", "expiry"])
async def test_result_during_automatic_visit_retry_waits_for_the_real_selection(
    window, work_clock, dedicated, monkeypatch, outcome,
):
    from main_logic.role_runtime import install_life
    from main_logic.role_runtime.life_agenda import NamingEdit

    factory, client = dedicated
    started, release = _hold_response(client)
    async with window() as (owner, studio):
        cover, _ = await _reserve_pair(owner, studio, work_clock)
        host = owner.component("reviews")
        assert (await _action(owner, "review"))["plan"]["status"] == "pending"
        await wait_until(started.is_set)
        item = host.active("life_plan")
        timer = item.timer
        with monkeypatch.context() as blocked:
            blocked.setattr(install_life, "_BUSY_RETRIES", (60,))
            blocked.setattr(HobbyLedger, "visit", Mock(side_effect=install_life.LedgerBusy()))
            assert studio.desk.select("work")
            await studio.wait_active_save()
            assert studio._retry and studio.work is None and not studio.credit_only
            release.set()
            await collect(host)
            assert plan(owner) is None and studio.settled_agenda() is None
            assert not any((f["plan"] or {}).get("advice") for f in _frames(owner))
        # No stale result can cross a change committed before the retry.
        book = HobbyLedger(*studio.identity, create=False)
        if outcome == "switch":
            book.visit(work_clock.day, choice="cover")
        elif outcome == "postpone":
            edit = NamingEdit(cover.id, book.read_agenda().revision, work_clock.day + timedelta(days=2))
            assert edit.apply(book, today=work_clock.day, authorized=lambda: True)
        elif outcome == "controller":
            owner.manager.websocket._neko_action_scope = "replacement"
        elif outcome == "expiry":
            monkeypatch.setattr(issues, "monotonic", lambda: item.issue._start + 120)
            timer._run()
        studio._retry._run()
        await studio.wait_active_save()
        current = (await _action(owner, "sync"))["plan"]
        if outcome == "controller":
            assert current is None  # The replacement page did not ask for a comparison yet.
            current = (await _action(owner, "compare"))["plan"]
        if outcome == "same":
            assert current["status"] == "ready" and current["advice"]["suggestion"] == "Wait"
            assert host.active("life_plan") is item and item.timer is timer and not timer.cancelled()
            assert (await _action(owner, "review"))["plan"] == current
        else:
            assert current["status"] == "available" and host.read(item) is None
            assert not any((f["plan"] or {}).get("advice") for f in _frames(owner))
        factory.assert_awaited_once()
        client.ainvoke.assert_awaited_once()
        owner.manager.session.stream_text.assert_not_awaited()


@pytest.mark.parametrize("finish", [
    "ready", "during_sync", "cancel", "postpone", "opt_out", "opt_out_while_reading", "disabled",
    "during_visit", "visit_switch",
])
async def test_real_shelf_clock_and_studio_share_one_manual_decision(create, tmp_path, monkeypatch, finish):
    from main_logic.role_runtime import install_life, install_work, life_settings, life_surface
    from utils import preferences

    started, release = asyncio.Event(), asyncio.Event()

    async def reasoner(question, facts):
        started.set()
        # Even a late provider response must not revive a withdrawn date.
        with suppress(asyncio.CancelledError):
            await release.wait()
        return reply(question, facts)

    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    if finish == "disabled":
        monkeypatch.delenv("NEKO_DELIBERATION")
    choices = {"companionHobbies": True}
    snapshot = SimpleNamespace(revision=1, settings=choices)
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value=choices))
    owner, host, reason = create(reasoner=reasoner)
    manager = owner.manager
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.lanlan_name = "A"
    manager.websocket = socket = SimpleNamespace(_neko_action_scope="page", send_json=AsyncMock())
    manager.session = object()
    install_work.install(owner)
    install_life.install(owner)
    studio = owner.component("life")
    studio.today = lambda: THURSDAY
    studio.desk.clock = lambda: 42.0
    book = HobbyLedger(*studio.identity)
    for kind, seconds in (("cover", 210), ("journal", 770)):
        draft = book.visit(THURSDAY, choice=kind)
        book.advance(draft.id, seconds=seconds, event_id=kind)

    def frames():
        return [c.args[0] for c in socket.send_json.await_args_list if c.args[0]["type"] == "life_surface"]

    async def action(op):
        before = len(frames())
        revision = frames()[-1]["revision"] if before else None
        await life_surface.handle(manager, socket, {"op": op, "revision": revision})
        result, = [f for f in frames()[before:] if f.get("op") == op]
        assert result["result"] == "ok"
        return result["plan"]

    await action("sync")
    await action("reserve")
    original = book.read_agenda()
    assert original.naming_day == FRIDAY
    local = await action("compare")
    assert local["next"] == "cover_layout"
    reason.assert_not_called()
    if finish == "disabled":
        assert (await action("review")) == local and local["status"] == "local"
        reason.assert_not_called()
        return
    assert local["status"] == "available"
    assert (await action("review"))["status"] == "pending"
    await asyncio.wait_for(started.wait(), 1)
    item = host.active("life_plan")
    assert item.sources == {"expression"}
    if finish in ("during_visit", "visit_switch"):
        entering, resume = asyncio.Event(), asyncio.Event()

        async def hold_visit(feature):
            entering.set()
            await resume.wait()
            return True

        timer = item.timer
        monkeypatch.setattr(install_work, "selected", hold_visit)
        visit = asyncio.create_task(action("work"))
        await asyncio.wait_for(entering.wait(), 1)
        try:
            assert studio.writing and studio.settled_agenda(allow_credit=True) is None
            release.set()
            await collect(host)
            assert plan(owner) is None
            assert not any((frame["plan"] or {}).get("advice") for frame in frames())
            if finish == "visit_switch":
                book.visit(THURSDAY, choice="cover")  # Another writer changed the active selection.
        finally:
            resume.set()
        result = await visit
        if finish == "during_visit":
            assert result["status"] == "ready" and result["advice"]["suggestion"] == "Wait"
            assert (await action("review")) == result
            assert host.active("life_plan") is item and item.timer is timer
        else:
            assert result["status"] == "available" and host.read(item) is None
            assert not any((frame["plan"] or {}).get("advice") for frame in frames())
        reason.assert_awaited_once()
        return
    # Entering work visits the actual ledger. Leaving at the same instant
    # observes the clock without crediting unearned time or changing either draft.
    await action("work")
    assert "specialist" in item.sources
    await action("leisure")
    assert item.sources == {"expression", "brainstem", "specialist"}
    expression.observe_voice(manager, "明天再聊")
    await asyncio.sleep(0)
    assert (await action("review"))["status"] == "pending"
    if finish == "cancel":
        await action("cancel")
        await action("reserve")
        assert (await action("compare"))["status"] == "available"
    elif finish == "postpone":
        later = await action("postpone")
        assert later["next"] == "journal" and later["status"] == "available"
    elif finish == "opt_out":
        choices["companionHobbies"] = False
        assert await action("sync") is None
    elif finish == "opt_out_while_reading":
        # Settings can change in another window while the studio is loading.
        reading, resume = asyncio.Event(), asyncio.Event()

        async def selected(feature):
            reading.set()
            await resume.wait()
            return True

        monkeypatch.setattr(install_work, "selected", selected)
        reader = asyncio.create_task(studio.refresh())
        await asyncio.wait_for(reading.wait(), timeout=1)
        choices["companionHobbies"] = False
        await life_settings.load(owner)
        choices["companionHobbies"] = True
        await life_settings.load(owner)
        resume.set()
        await reader
        await action("sync")
        assert (await action("compare"))["status"] == "available"
    elif finish == "during_sync":
        refreshing, resume = asyncio.Event(), asyncio.Event()

        async def load(**kwargs):
            refreshing.set()
            await resume.wait()
            return snapshot

        monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", load)
        sync = asyncio.create_task(action("sync"))
        await asyncio.wait_for(refreshing.wait(), timeout=1)
    release.set()
    await collect(host)
    if finish in ("cancel", "postpone", "opt_out", "opt_out_while_reading"):
        assert host.read(item) is None
        if finish in ("cancel", "postpone"):
            assert book.read_agenda().revision > original.revision
        assert not any((f["plan"] or {}).get("advice") for f in frames())
    else:
        if finish == "during_sync":
            resume.set()
            assert (await sync)["status"] == "ready"
            await asyncio.sleep(0)
        await wait_until(lambda: frames()[-1]["plan"]["status"] == "ready")
        pushed, = [f for f in frames() if (f["plan"] or {}).get("advice")]
        assert pushed.get("op") == ("sync" if finish == "during_sync" else None)
        assert pushed["plan"]["advice"]["suggestion"] == "Wait"
        assert book.read_agenda() == original
    reason.assert_awaited_once()
    assert resources.inference_budget.snapshot()["deliberation"]["attempts"] == 1
