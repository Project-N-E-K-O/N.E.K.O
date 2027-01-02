"""Explicit text → real local writer → role supervisor. Only model and wall clock are synthetic."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger, LedgerBusy
from main_logic.role_runtime import (
    action_confirm, composition, expression, install_life, install_stage, install_work, resources, settings,
)
from main_logic.role_runtime.stage_time import stage_settlement
from tests.unit.test_installed_life import _before_studio_refresh, _handoff_controller, _waiting_writer
from tests.unit.test_installed_work import _say
from tests.unit.test_role_expression import _owner
from tests.unit.test_role_supervisor import collect, reply


ADOPT = "把这件作品的下一阶段定为目标"
CANCEL = "撤销这件作品的阶段目标"
BUDGET = "把这件作品的阶段工时预算设为十分钟"
READ = "这件作品的阶段工时预算还剩多久？"
CLEAR = "清除这件作品的阶段工时预算"


@pytest.fixture
def work_clock(monkeypatch):
    # The real composition root installs the desk inside get_runtime(). Set
    # its clock before constructing either the manager or its role runtime.
    now = SimpleNamespace(seconds=0.0)
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now.seconds))
    return now


@pytest.fixture
async def project(tmp_path, monkeypatch, work_clock):
    from utils import preferences
    from tests.unit.test_core_game_route_memory_contract import (
        _make_callback_media_manager, _make_offline_session_for_callback_media,
    )

    monkeypatch.setenv("NEKO_HOBBIES", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    reason = AsyncMock(side_effect=reply)
    monkeypatch.setattr(settings, "configured_reasoner", lambda: reason)
    manager = _make_callback_media_manager(_make_offline_session_for_callback_media())
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.user_language = "zh-CN"
    manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    owner = _owner(monkeypatch, manager)
    expression.install(owner)
    composition.install_reviews(owner)
    install_work.install(owner)
    install_life.install(owner)
    install_stage.install(owner)
    life = owner.component("life")
    assert life and owner.component("stage")
    assert life.desk is owner.component("work")
    assert life.desk.clock() == work_clock.seconds == 0.0
    try:
        yield owner, life, reason
    finally:
        await owner.aclose()


async def answer_stage_offer(owner, choice="yes") -> str | None:
    """Simulate the user's choice on the actual role-local card, if one was offered."""
    inbox = owner.component("action_confirmation")
    if inbox is None or inbox.pending is None:
        return None
    await asyncio.sleep(0)
    card = inbox.pending
    assert card and card.delivered
    return await action_confirm.answer(
        card.task_id, {"question_id": card.id, "choice": choice},
        {owner.manager.lanlan_name: owner.manager}, action_scope="controller",
    )


async def _settle(owner):
    await answer_stage_offer(owner)
    await owner.component("stage").settle()
    await owner.component("life").settle()


@pytest.mark.asyncio
async def test_confirmed_stage_through_real_typed_entry(project, monkeypatch):
    from main_logic import core, public_knowledge
    from tests.unit.test_turn_context_providers import tc, _memory_payload, _knowledge_payload

    owner, life, reason = project
    manager = owner.manager
    manager.session_start_time = None
    manager.memory_server_port = 1

    async def synthetic(url, payload, *, deadline):
        return _memory_payload() if "memory" in url else _knowledge_payload()

    monkeypatch.setattr(tc, "_post_json", synthetic)
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: True)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *args: None)

    async def ask(text):
        send = manager.session.stream_text = AsyncMock()
        await core.LLMSessionManager._process_stream_data_internal(
            manager, {"input_type": "text", "data": text},
        )
        assert send.await_count == 1
        await _settle(owner)
        context = send.await_args.kwargs["turn_context"]
        return context

    await ask("一起工作吧")
    assert life.work and not life.work.goal.pending
    adopt = await ask(ADOPT)
    assert json.loads(adopt.read_advice())["role_observation"]["project_request"] == "applied"
    allocated = await ask(BUDGET)
    assert json.loads(allocated.read_advice())["role_observation"]["remaining_s"] == 600
    book = HobbyLedger(*life.identity, create=False)
    assert book.saved_stage_goal().pending
    assert book.saved_stage_budget().needed_s == 900
    assert book.saved_stage_budget().remaining_s == 600
    first = await ask("这件作品的阶段目标来得及吗？")
    host = owner.component("reviews")
    await collect(host)
    question = host.last_question("stage_time")
    assert question is not None and host.last is None
    facts = {key: value for key, _, value in question.facts}
    assert facts["needed_s_since_settlement"] == "900"
    assert facts["budget_s_since_settlement"] == "600"
    assert stage_settlement(facts)["stage_shortfall_s"] == 300
    line = json.loads(first.read_advice())["role_observation"]["answer"]
    assert "15" in line and "10" in line and "5" in line
    assert line in first.request_ephemeral().content
    same = await ask("这段时间还够吗？")
    assert json.loads(same.read_advice())["role_observation"]["answer"] == line
    await collect(host)
    reason.assert_not_called()
    strategy = await ask("那具体怎么安排？")
    await collect(host)
    reason.assert_awaited_once()
    assert host.last.issue.matches(question)
    assert json.loads(strategy.read_advice())["advice"]["suggestion"] == "Wait"
    changed = await ask("把这件作品的阶段工时预算改为20分钟")
    assert same.read_advice() is None and host.last is None
    assert strategy.read_advice() is None and host.last_question("stage_time") is None
    assert json.loads(changed.read_advice())["role_observation"]["remaining_s"] == 1200
    assert book.saved_stage_budget().remaining_s == 1200
    await ask(CLEAR)
    assert book.saved_stage_budget().minutes is None
    await ask(CANCEL)
    assert not book.saved_stage_goal().pending and book.saved_stage_budget() is None


@pytest.mark.asyncio
async def test_questions_quotes_and_voice_never_write(project):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    before = book.saved_stage_goal()
    for phrase in (
        "现在是什么模式？", "今天画什么？", "这件作品的阶段目标是什么？",
        "采纳这一步，把这件作品推进到下一阶段", "“" + ADOPT + "”", ADOPT + "？", BUDGET, READ,
    ):
        _say(owner, phrase)
        await _settle(owner)
        assert book.saved_stage_goal() == before
    _say(owner, ADOPT, "voice")
    await _settle(owner)
    assert book.saved_stage_goal() == before
    _say(owner, ADOPT)
    await _settle(owner)
    _say(owner, BUDGET)
    await _settle(owner)
    before = book.saved_stage_budget()
    read = _say(owner, READ)
    assert json.loads(read())["role_observation"]["remaining_s"] == 600
    _say(owner, "撤销这件作品的阶段工时预算？")
    assert not life.writing and book.saved_stage_budget() == before
    _say(owner, "/neko leisure")
    await _settle(owner)
    _say(owner, CANCEL)
    await _settle(owner)
    assert book.saved_stage_budget() == before


@pytest.mark.asyncio
async def test_new_turn_before_commit_invalidates_pending_edit(project):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    pending = _say(owner, ADOPT)
    assert json.loads(pending())["role_observation"]["project_request"] == "pending"
    _say(owner, "先算了")
    await _settle(owner)
    assert pending() is None and not life.work.goal.pending
    assert not HobbyLedger(*life.identity, create=False).saved_stage_goal().pending


@pytest.mark.asyncio
async def test_leaving_work_credits_only_elapsed_time(project, work_clock):
    owner, life, _ = project
    for command in ("/neko work", ADOPT, BUDGET):
        _say(owner, command)
        await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    before = book.saved_stage_budget()
    assert before.credited_s == 0.0
    work_clock.seconds = 0.031
    assert life.desk.clock() == 0.031
    _say(owner, "/neko leisure")
    await _settle(owner)
    assert book.saved_stage_budget() == replace(before, credited_s=0.031)


@pytest.mark.asyncio
@pytest.mark.parametrize("reallocate", [False, True])
async def test_budget_starts_at_the_edit_without_resetting_the_save_tick(project, work_clock, reallocate):
    owner, life, _ = project
    actions = ("/neko work", ADOPT, BUDGET) if reallocate else ("/neko work", ADOPT)
    for command in actions:
        _say(owner, command)
        await _settle(owner)
    timer = life._timer
    work_clock.seconds = 60
    action = "把这件作品的阶段工时预算改为1分钟" if reallocate else "给这件作品的阶段目标分配1分钟有效工时"
    change = _say(owner, action)
    await _settle(owner)
    assert json.loads(change())["role_observation"]["project_request"] == "applied"
    assert life._timer is timer and not timer.cancelled()
    work_clock.seconds = 90
    timer.cancel()
    life._save()
    await _settle(owner)
    saved = HobbyLedger(*life.identity, create=False).saved_stage_budget()
    assert saved.credited_s == 90 and saved.remaining_s == 30 and saved.baseline_s == 60
    assert json.loads(_say(owner, READ)())["role_observation"]["remaining_s"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [CLEAR, CANCEL])
async def test_removing_a_stage_or_budget_keeps_the_work_already_done(project, work_clock, command):
    owner, life, _ = project
    for action in ("/neko work", ADOPT, BUDGET):
        _say(owner, action)
        await _settle(owner)
    work_clock.seconds = 60
    changed = _say(owner, command)
    await _settle(owner)
    assert json.loads(changed())["role_observation"]["project_request"] == "applied"
    assert life.work.seconds == 60 and life.pending_seconds() == 0
    assert life.work.goal.pending == (command == CLEAR)
    assert life.work.budget is None or life.work.budget.minutes is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_failed_or_completed_work_cannot_take_an_edit_for_the_old_stage(project, work_clock, monkeypatch, failed):
    owner, life, _ = project
    for action in ("/neko work", ADOPT, BUDGET):
        _say(owner, action)
        await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    before = book.saved_stage_budget()
    if failed:
        monkeypatch.setattr(HobbyLedger, "advance_interval", lambda *a, **kw: (None, 0.0))
    work_clock.seconds = 60 if failed else 900
    changed = _say(owner, "把这件作品的阶段工时预算改为1分钟")
    await _settle(owner)
    assert json.loads(changed())["role_observation"]["project_request"] == "not_executed"
    if failed:
        assert book.saved_stage_budget() == before
    else:
        assert life.work.stage == 2 and life.work.seconds == 900
        assert not life.work.goal.pending and book.saved_stage_budget() is None
        assert book.latest_stage_result().minutes == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [ADOPT, BUDGET])
async def test_stage_edit_after_credit_survives_a_failed_display_refresh(project, work_clock, monkeypatch, action):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    if action == BUDGET:
        _say(owner, ADOPT)
        await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    original = life.work
    snapshot = HobbyLedger.snapshot
    failed = False

    def fail_first_refresh(self, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("display unavailable after credit")
        return snapshot(self, **kwargs)

    monkeypatch.setattr(HobbyLedger, "snapshot", fail_first_refresh)
    work_clock.seconds = 60
    read = _say(owner, action)
    await _settle(owner)
    assert failed and book.read(original.id).seconds == 60
    result = json.loads(read())["role_observation"]["project_request"]
    work_clock.seconds = 90
    _say(owner, "/neko leisure")
    await _settle(owner)
    assert (result, book.read(original.id).seconds) == ("applied", 90)
    assert book.saved_stage_goal().pending
    if action == BUDGET:
        saved = book.saved_stage_budget()
        assert saved.baseline_s == 60 and saved.remaining_s == 570


@pytest.mark.asyncio
async def test_busy_stage_edit_does_not_stop_the_clock_or_replay_the_edit(project, work_clock, monkeypatch):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    original = life.work
    busy = Mock(side_effect=LedgerBusy)
    monkeypatch.setattr(HobbyLedger, "change_stage_goal", busy)
    work_clock.seconds = 60
    read = _say(owner, ADOPT)
    await _settle(owner)
    assert json.loads(read())["role_observation"]["project_request"] == "not_executed"

    work_clock.seconds = 90
    _say(owner, "/neko leisure")
    await _settle(owner)
    busy.assert_called_once()
    saved = book.read(original.id)
    assert not saved.goal.pending and saved.seconds == 90


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [ADOPT, BUDGET])
async def test_stage_receipt_survives_unavailable_post_commit_snapshot(project, monkeypatch, action):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    if action == BUDGET:
        _say(owner, ADOPT)
        await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)

    def unavailable(*args, **kwargs):
        raise OSError("snapshot unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(HobbyLedger, "snapshot", unavailable)
        read = _say(owner, action)
        await _settle(owner)
        assert book.saved_stage_goal().pending
        if action == BUDGET:
            assert book.saved_stage_budget().remaining_s == 600
        assert life.settled_draft() is None
        assert json.loads(read())["role_observation"] == {"project_request": "applied"}

    _say(owner, "/neko desk")
    await _settle(owner)
    assert life.settled_draft().goal == book.saved_stage_goal()
    assert life.work.budget == book.saved_stage_budget()


@pytest.mark.asyncio
async def test_completed_edit_keeps_receipt_while_another_save_is_running(project, work_clock):
    owner, life, _ = project
    for action in ("/neko work", ADOPT):
        _say(owner, action)
        await _settle(owner)
    read = _say(owner, BUDGET)
    await _settle(owner)
    assert json.loads(read())["role_observation"]["project_request"] == "applied"
    work_clock.seconds = 90
    life._timer.cancel()
    life._save()
    assert life.writing
    assert json.loads(read())["role_observation"] == {"project_request": "applied"}
    await _settle(owner)
    refreshed = json.loads(read())["role_observation"]
    assert refreshed["project_request"] == "applied" and refreshed["remaining_s"] == 510
    _say(owner, "/neko leisure")
    assert read() is None


@pytest.mark.asyncio
async def test_disabled_runtime_ignores_explicit_stage_input(project, monkeypatch):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    before = book.saved_stage_goal()
    stage = owner.component("stage")
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert _say(owner, ADOPT) is None
    assert owner.component("stage") is None
    await stage.settle()
    await life.settle()
    assert book.saved_stage_goal() == before

@pytest.mark.asyncio
async def test_goal_change_needs_an_actual_click_and_a_current_target(project):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    _say(owner, ADOPT)
    await owner.component("stage").settle()
    assert not book.saved_stage_goal().pending
    assert await answer_stage_offer(owner, "no") == "declined"
    assert not book.saved_stage_goal().pending
    _say(owner, ADOPT)
    assert await answer_stage_offer(owner) == "applied"
    assert book.saved_stage_goal().pending
    _say(owner, CANCEL)
    await asyncio.sleep(0)
    card = owner.component("action_confirmation").pending
    assert card.delivered
    _say(owner, READ)
    assert await action_confirm.answer(
        card.task_id, {"question_id": card.id, "choice": "yes"},
        {owner.manager.lanlan_name: owner.manager}, action_scope="controller",
    ) == "not_taken"
    assert book.saved_stage_goal().pending


@pytest.mark.asyncio
async def test_no_panel_cannot_authorize_an_edit(project):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    owner.manager.websocket = None
    answer = _say(owner, ADOPT)
    await _settle(owner)
    assert not life.work.goal.pending
    assert json.loads(answer())["role_observation"]["project_request"] == "not_executed"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [ADOPT, BUDGET])
@pytest.mark.parametrize("boundary", [
    "unchanged", "window", "renewed", "committed", "disabled", "reopened", "committed_then_disabled",
])
async def test_confirmed_stage_handoff_at_the_writer(project, monkeypatch, action, boundary):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    if action == BUDGET:
        _say(owner, ADOPT)
        await _settle(owner)
    ledger = HobbyLedger(*life.identity, create=False)
    before = ledger.saved_stage_goal(), ledger.saved_stage_budget()
    read = _say(owner, action)
    committed = boundary in ("committed", "committed_then_disabled")
    pause = _before_studio_refresh(monkeypatch) if committed else _waiting_writer(ledger, monkeypatch)
    with pause as waiting:
        click = asyncio.create_task(answer_stage_offer(owner))
        await asyncio.wait_for(waiting.wait(), 3)
        assert not click.done()
        if committed:
            assert (ledger.saved_stage_goal(), ledger.saved_stage_budget()) != before
        if boundary in ("disabled", "reopened", "committed_then_disabled"):
            life.creation_changed(False)
            if boundary == "reopened":
                life.creation_changed(True)
        elif boundary != "unchanged":
            _handoff_controller(owner, "window" if committed else boundary)
    result = await click
    await _settle(owner)
    applied = boundary == "unchanged" or committed
    if not applied:
        assert (ledger.saved_stage_goal(), ledger.saved_stage_budget()) == before
    elif action == ADOPT:
        assert ledger.saved_stage_goal().pending
    else:
        assert ledger.saved_stage_budget().remaining_s == 600
    assert result == ("applied" if applied else "not_taken")
    assert json.loads(read())["role_observation"]["project_request"] == ("applied" if applied else "not_executed")


@pytest.mark.asyncio
async def test_cancelled_click_does_not_report_a_committed_edit_as_failed(project, monkeypatch):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)
    read = _say(owner, ADOPT)
    paused, proceed = asyncio.Event(), asyncio.Event()
    selected = install_work.selected

    async def wait_for_settings(feature):
        if feature == "hobbies":
            paused.set()
            await proceed.wait()
        return await selected(feature)

    monkeypatch.setattr(install_work, "selected", wait_for_settings)
    click = asyncio.create_task(answer_stage_offer(owner))
    try:
        await asyncio.wait_for(paused.wait(), timeout=3)
        click.cancel()
        with pytest.raises(asyncio.CancelledError):
            await click
        assert json.loads(read())["role_observation"]["project_request"] == "pending"
    finally:
        proceed.set()
    await owner.component("stage").settle()
    await life.settle()
    assert book.saved_stage_goal().pending
    assert json.loads(read())["role_observation"]["project_request"] == "applied"


@pytest.mark.asyncio
async def test_leaving_and_returning_to_work_expires_an_old_stage_card(project):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    _say(owner, ADOPT)
    await asyncio.sleep(0)
    card = owner.component("action_confirmation").pending
    assert card and card.delivered
    life.desk.select("leisure")
    life.desk.select("work")
    assert await action_confirm.answer(
        card.task_id, {"question_id": card.id, "choice": "yes"},
        {owner.manager.lanlan_name: owner.manager}, action_scope="controller",
    ) == "not_taken"
    await life.settle()
    assert not life.work.goal.pending
