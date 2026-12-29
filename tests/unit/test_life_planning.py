"""The shelf uses settled drafts and the ordinary shared review service."""

import asyncio
import json
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger, WorkInfo
from main_logic.role_runtime import expression, life_planning, resources
from main_logic.role_runtime.life_planning import plan, refresh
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
        studio.agenda = SimpleNamespace(
            cover=cover, journal=story, naming_day=FRIDAY, naming_cover=cover, revision=1,
        )
        studio.settled_agenda = lambda: studio.agenda
        return owner, host, reason, studio, notify

    return make


def change(studio, **fields):
    studio.agenda = SimpleNamespace(**{**vars(studio.agenda), **fields})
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


@pytest.mark.parametrize("case", ["move", "cancel_rebook", "day", "reload", "session", "socket", "progress", "disable"])
async def test_old_review_cannot_follow_a_new_target_or_controller(shelf, monkeypatch, case):
    owner, host, reason, studio, _ = shelf()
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
    elif case == "progress":
        change(studio, journal=replace(studio.agenda.journal, seconds=830))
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
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass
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
    assert plan(owner) == {**local, "status": "local"}
    assert reason.await_count == int(case != "budget")
    notify.assert_called_once_with(owner)
