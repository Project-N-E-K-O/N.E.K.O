"""Explicit text → real local writer → role supervisor. Only model and wall clock are synthetic."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.hobby_ledger import HobbyLedger, LedgerBusy
from main_logic.role_runtime import (
    composition, expression, install_life, install_stage, install_work, intent_stage,
    resources, runtime, settings,
)
from main_logic.role_runtime.stage_time import stage_settlement
from tests.unit.test_installed_work import _say
from tests.unit.test_role_expression import _owner
from tests.unit.test_role_supervisor import collect, reply


ADOPT = "把这件作品的下一阶段定为目标"
CANCEL = "撤销这件作品的阶段目标"
BUDGET = "把这件作品的阶段工时预算设为十分钟"
READ = "这件作品的阶段工时预算还剩多久？"
CLEAR = "清除这件作品的阶段工时预算"


# The model is a test double. Never infer its result from the sample text.
ADOPT_REQUEST = (ADOPT, "stage_adopt", {})
CANCEL_REQUEST = (CANCEL, "stage_cancel", {})
BUDGET_REQUEST = (BUDGET, "stage_budget", {"op": "set", "minutes": 10})
CLEAR_REQUEST = (CLEAR, "stage_budget", {"op": "clear"})
READ_REQUEST = (READ, "stage_read", {"kind": "current"})


async def _stage(owner, request):
    text, action, args = request
    read = _say(owner, text)
    offer = intent_stage.capture(read.turn)
    assert await offer.apply(action, args, "request")
    return read


async def _start(owner, *requests):
    _say(owner, "/neko work")
    await _settle(owner)
    for request in requests:
        await _stage(owner, request)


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
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    reason = AsyncMock(side_effect=reply)
    monkeypatch.setattr(settings, "configured_reasoner", lambda: reason)
    manager = _make_callback_media_manager(_make_offline_session_for_callback_media())
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    manager.user_language = "zh-CN"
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


async def _settle(owner):
    await owner.component("stage").settle()
    await owner.component("life").settle()


@pytest.mark.asyncio
async def test_confirmed_stage_through_real_typed_entry(project, monkeypatch):
    from main_logic import core, intent_decision, public_knowledge
    from main_logic.role_runtime import intent_confirm
    from tests.unit.test_turn_context_providers import tc, _memory_payload, _knowledge_payload
    from utils.locale_text import get_locale_text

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

    decide = AsyncMock()
    monkeypatch.setattr(intent_decision, "decide", decide)
    manager.render_chat_blocks = AsyncMock(return_value=True)

    frames = asyncio.Queue()

    async def receive_card(frame):
        if frame.get("type") == "nekopower_question":
            frames.put_nowait(frame)

    manager.websocket = SimpleNamespace(send_json=receive_card)
    managers = {manager.lanlan_name: manager}

    def saved():
        return book.saved_stage_goal(), book.saved_stage_budget()

    async def ask(text, action=None, args=None, *, choice=None):
        before = saved() if choice else None
        decide.reset_mock()
        decide.return_value = ({"action": action, "args": args, "confidence": 0.97, "source": "request"}
                               if action else None)
        manager.render_chat_blocks.reset_mock()
        send = manager.session.stream_text = AsyncMock()
        await core.LLMSessionManager._process_stream_data_internal(
            manager, {"input_type": "text", "data": text, "source": "react-chat-window"},
        )
        send.assert_awaited_once()
        task = owner.component("expression").intent_task
        if choice:
            opened = await asyncio.wait_for(frames.get(), 3)
            assert opened["lanlan_name"] == manager.lanlan_name
            question = opened["question"]
            assert question["kind"] == "confirmation" and question["id"] == opened["question_id"]
            name = "story" if life.work.kind == "journal" else "cover"
            title = get_locale_text(manager.user_language, f"companionSession.album.{name}", "")
            assert title and title in question["question"]
            if action == "stage_budget" and args["op"] == "set":
                assert str(args["minutes"]) in question["question"]
            assert task is not None and not task.done()
            assert not life.writing and saved() == before
            manager.render_chat_blocks.assert_not_awaited()
            payload = {"question_id": opened["question_id"], "choice": choice}
            assert intent_confirm.answer(opened["task_id"], payload, managers)
        if task is not None:
            await asyncio.wait_for(task, 5)
        await _settle(owner)
        if choice:
            closed = frames.get_nowait()
            assert closed["question"] is None and closed["question_id"] == opened["question_id"]
            if choice == "yes":
                assert saved() != before
            else:
                assert saved() == before
        assert frames.empty()
        send.assert_awaited_once()
        if action:
            decide.assert_awaited_once()
            assert decide.await_args.args[0] == text
            assert action in decide.await_args.kwargs["options"]
            if choice == "no":
                manager.render_chat_blocks.assert_not_awaited()
            elif action != "review_stage":
                manager.render_chat_blocks.assert_awaited_once()
                assert manager.render_chat_blocks.await_args.kwargs["source"] == "system"
        else:
            decide.assert_not_called()
        return send.await_args.kwargs["turn_context"]

    await ask("/neko work")
    assert life.work and not life.work.goal.pending
    book = HobbyLedger(*life.identity, create=False)
    await ask(*ADOPT_REQUEST, choice="no")
    adopt = await ask("先把眼下这一步当作里程碑吧", "stage_adopt", {}, choice="yes")
    assert json.loads(adopt.read_advice())["role_observation"]["project_request"] == "applied"
    await ask(*BUDGET_REQUEST, choice="no")
    allocated = await ask("这一稿先给你十分钟", "stage_budget", {"op": "set", "minutes": 10}, choice="yes")
    assert json.loads(allocated.read_advice())["role_observation"]["remaining_s"] == 600
    assert book.saved_stage_goal().pending
    assert book.saved_stage_budget().needed_s == 900
    assert book.saved_stage_budget().remaining_s == 600
    await ask("再加到二十分钟吧", "stage_budget", {"op": "set", "minutes": 20}, choice="no")
    await ask(*CLEAR_REQUEST, choice="no")
    await ask(*CANCEL_REQUEST, choice="no")
    current = saved()
    read = await ask("这稿还剩几分钟工时？", "stage_read", {"kind": "current"})
    assert json.loads(read.read_advice())["role_observation"]["remaining_s"] == 600
    pair = await ask("封面跟短篇先做哪份？", "stage_compare", {"scope": "ask"})
    assert json.loads(pair.read_advice())["role_observation"]["stage_comparison"] == "need_two_adopted_drafts"
    assert saved() == current

    first = await ask("这件作品的阶段目标来得及吗？", "review_stage", {"kind": "facts"})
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
    same = await ask("这段时间还够吗？", "review_stage", {"kind": "facts"})
    assert json.loads(same.read_advice())["role_observation"]["answer"] == line
    await collect(host)
    reason.assert_not_called()
    strategy = await ask("那具体怎么安排？", "review_stage", {"kind": "strategy"})
    await collect(host)
    reason.assert_awaited_once()
    assert host.last.issue.matches(question)
    assert json.loads(strategy.read_advice())["advice"]["suggestion"] == "Wait"
    changed = await ask("把这件作品的阶段工时预算改为20分钟", "stage_budget",
                        {"op": "set", "minutes": 20}, choice="yes")
    assert same.read_advice() is None and host.last is None
    assert strategy.read_advice() is None and host.last_question("stage_time") is None
    assert json.loads(changed.read_advice())["role_observation"]["remaining_s"] == 1200
    assert book.saved_stage_budget().remaining_s == 1200
    await ask(*CLEAR_REQUEST, choice="yes")
    assert book.saved_stage_budget().minutes is None
    await ask(*CANCEL_REQUEST, choice="yes")
    assert not book.saved_stage_goal().pending and book.saved_stage_budget() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revise", "decline", "connection", "budget", "during", "expired", "not_sent", "cold"])
async def test_only_a_delivered_question_about_this_draft_can_frame_a_revision(project, monkeypatch, change):
    from main_logic import core, intent_decision, public_knowledge
    from main_logic.role_runtime import intent_confirm

    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST)
    book = HobbyLedger(*life.identity, create=False)
    manager = owner.manager
    manager._start_turn_context = Mock(return_value=None)
    manager._collect_turn_context = AsyncMock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.render_chat_blocks = AsyncMock(return_value=True)
    manager.session.stream_text = AsyncMock()
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    frames, closing = asyncio.Queue(), asyncio.Event()
    hold = asyncio.Event()
    contexts = []

    async def send(frame):
        if frame.get("question"):
            if change == "not_sent":
                raise OSError("not delivered")
            frames.put_nowait(frame)
        elif change == "decline":
            closing.set()
            await hold.wait()

    manager.websocket = SimpleNamespace(send_json=send)
    managers = {manager.lanlan_name: manager}

    async def decide(_, *, context, reserve, options, **kwargs):
        assert reserve()
        contexts.append(context)
        if len(contexts) == 2 and change == "during":
            life.work = replace(life.work, budget=replace(life.work.budget, revision="new-during"))
        if len(contexts) == 1 or change in ("revise", "decline", "during"):
            assert "stage_budget" in options
            return dict(action="stage_budget", source="request", confidence=1.0,
                        args={"op": "set", "minutes": 37 if len(contexts) == 1 else 15})
        return None

    monkeypatch.setattr(intent_decision, "decide", decide)

    async def message(text):
        await manager._process_stream_input({"input_type": "text", "source": "react-chat-window", "data": text})
        return owner.component("expression").intent_task

    def answer(frame, choice):
        return intent_confirm.answer(frame["task_id"], {"question_id": frame["question_id"], "choice": choice}, managers)

    if change == "cold":
        with resources.inference_budget.intent_attempt("peer", explore=True, continuation=False) as used:
            assert used
    first = await message("暂给这份作品三十七分钟。")
    if change == "not_sent":
        if first:
            await first
    else:
        question = await asyncio.wait_for(frames.get(), 2)
        assert "37" in question["question"]["question"]
    if change == "decline":
        assert answer(question, "no")
        await asyncio.wait_for(closing.wait(), 2)
    elif change == "connection":
        manager.websocket = SimpleNamespace(send_json=send)
    elif change == "budget":
        life.work = replace(life.work, budget=replace(life.work.budget, revision="different"))
    elif change == "expired":
        view = owner.component("expression")
        view.last_receipt = replace(view.last_receipt, deadline=0)

    try:
        second = await message("好啊，改成十五分钟。")
    finally:
        hold.set()
    if first:
        await asyncio.gather(first, return_exceptions=True)
    if change in ("revise", "decline"):
        revised = await asyncio.wait_for(frames.get(), 2)
        assert revised["question_id"] != question["question_id"] and "15" in revised["question"]["question"]
        assert not answer(question, "yes")
        assert book.saved_stage_budget().minutes is None
        assert answer(revised, "yes")
    if second:
        await asyncio.wait_for(second, 3)
    assert manager.session.stream_text.await_count == 2
    assert resources.inference_budget.snapshot()["intent"]["attempts"] == 2
    if change == "cold":
        assert len(contexts) == 1
        return
    assert len(contexts) == 2
    context = contexts[1]
    assert "37" not in context and "三十七" not in context
    if change == "during":
        assert "milestone allowance" in context and frames.empty()
        assert book.saved_stage_budget().minutes is None
    elif change in ("revise", "decline"):
        assert "milestone allowance" in context
        assert ("declined" if change == "decline" else "unconfirmed") in context.lower()
        assert book.saved_stage_budget().minutes == 15
    else:
        assert "unconfirmed" not in context.lower() and "declined" not in context
        assert book.saved_stage_budget().minutes is None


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
    voice = _say(owner, ADOPT, "voice")
    offer = intent_stage.capture(voice.turn)
    assert "stage_adopt" not in offer.options
    assert await offer.apply("stage_adopt", {}, "request") is None
    await _settle(owner)
    assert book.saved_stage_goal() == before
    await _stage(owner, ADOPT_REQUEST)
    await _settle(owner)
    await _stage(owner, BUDGET_REQUEST)
    await _settle(owner)
    before = book.saved_stage_budget()
    read = await _stage(owner, READ_REQUEST)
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
    offer = intent_stage.capture(pending.turn)
    task = asyncio.create_task(offer.apply("stage_adopt", {}, "request"))
    await asyncio.sleep(0)
    assert json.loads(pending())["role_observation"]["project_request"] == "pending"
    _say(owner, "先算了")
    assert await task is None
    await _settle(owner)
    assert pending() is None and not life.work.goal.pending
    assert not HobbyLedger(*life.identity, create=False).saved_stage_goal().pending


@pytest.mark.asyncio
async def test_leaving_work_credits_only_elapsed_time(project, work_clock):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST, BUDGET_REQUEST)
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
    await _start(owner, ADOPT_REQUEST)
    if reallocate:
        await _stage(owner, BUDGET_REQUEST)
    timer = life._timer
    work_clock.seconds = 60
    action = "把这件作品的阶段工时预算改为1分钟" if reallocate else "给这件作品的阶段目标分配1分钟有效工时"
    change = await _stage(owner, (action, "stage_budget", {"op": "set", "minutes": 1}))
    await _settle(owner)
    assert json.loads(change())["role_observation"]["project_request"] == "applied"
    assert life._timer is timer and not timer.cancelled()
    work_clock.seconds = 90
    timer.cancel()
    life._save()
    await _settle(owner)
    saved = HobbyLedger(*life.identity, create=False).saved_stage_budget()
    assert saved.credited_s == 90 and saved.remaining_s == 30 and saved.baseline_s == 60
    assert json.loads((await _stage(owner, READ_REQUEST))())["role_observation"]["remaining_s"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [CLEAR_REQUEST, CANCEL_REQUEST])
async def test_removing_a_stage_or_budget_keeps_the_work_already_done(project, work_clock, command):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST, BUDGET_REQUEST)
    work_clock.seconds = 60
    changed = await _stage(owner, command)
    await _settle(owner)
    assert json.loads(changed())["role_observation"]["project_request"] == "applied"
    assert life.work.seconds == 60 and life.pending_seconds() == 0
    assert life.work.goal.pending == (command == CLEAR_REQUEST)
    assert life.work.budget is None or life.work.budget.minutes is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_failed_or_completed_work_cannot_take_an_edit_for_the_old_stage(project, work_clock, monkeypatch, failed):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST, BUDGET_REQUEST)
    book = HobbyLedger(*life.identity, create=False)
    before = book.saved_stage_budget()
    if failed:
        monkeypatch.setattr(HobbyLedger, "advance_interval", lambda *a, **kw: (None, 0.0))
    work_clock.seconds = 60 if failed else 900
    changed = await _stage(owner, ("这一步改成一分钟吧", "stage_budget", {"op": "set", "minutes": 1}))
    await _settle(owner)
    assert json.loads(changed())["role_observation"]["project_request"] == "not_executed"
    if failed:
        assert book.saved_stage_budget() == before
    else:
        assert life.work.stage == 2 and life.work.seconds == 900
        assert not life.work.goal.pending and book.saved_stage_budget() is None
        assert book.latest_stage_result().minutes == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [ADOPT_REQUEST, BUDGET_REQUEST])
async def test_stage_edit_after_credit_survives_a_failed_display_refresh(project, work_clock, monkeypatch, action):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    if action == BUDGET_REQUEST:
        await _stage(owner, ADOPT_REQUEST)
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
    read = await _stage(owner, action)
    await _settle(owner)
    assert failed and book.read(original.id).seconds == 60
    result = json.loads(read())["role_observation"]["project_request"]
    work_clock.seconds = 90
    _say(owner, "/neko leisure")
    await _settle(owner)
    assert (result, book.read(original.id).seconds) == ("applied", 90)
    assert book.saved_stage_goal().pending
    if action == BUDGET_REQUEST:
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
    read = await _stage(owner, ADOPT_REQUEST)
    await _settle(owner)
    assert json.loads(read())["role_observation"]["project_request"] == "not_executed"

    work_clock.seconds = 90
    _say(owner, "/neko leisure")
    await _settle(owner)
    busy.assert_called_once()
    saved = book.read(original.id)
    assert not saved.goal.pending and saved.seconds == 90


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [ADOPT_REQUEST, BUDGET_REQUEST])
async def test_stage_receipt_survives_unavailable_post_commit_snapshot(project, monkeypatch, action):
    owner, life, _ = project
    _say(owner, "/neko work")
    await _settle(owner)
    if action == BUDGET_REQUEST:
        await _stage(owner, ADOPT_REQUEST)
        await _settle(owner)
    book = HobbyLedger(*life.identity, create=False)

    def unavailable(*args, **kwargs):
        raise OSError("snapshot unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(HobbyLedger, "snapshot", unavailable)
        read = await _stage(owner, action)
        await _settle(owner)
        assert book.saved_stage_goal().pending
        if action == BUDGET_REQUEST:
            assert book.saved_stage_budget().remaining_s == 600
        assert life.settled_draft() is None
        assert json.loads(read())["role_observation"] == {"project_request": "applied"}

    _say(owner, "/neko desk")
    await _settle(owner)
    assert life.settled_draft().goal == book.saved_stage_goal()
    assert life.work.budget == book.saved_stage_budget()


@pytest.mark.asyncio
async def test_stage_focus_only_gets_events_from_adoption_or_budget_edits(project, work_clock):
    owner, life, _ = project
    await _start(owner)

    def observe():
        return intent_stage.capture(_say(owner, "…").turn)

    available = observe()
    assert available.focus and available.event is None
    await _stage(owner, ADOPT_REQUEST)
    adopted = observe().event
    assert adopted and observe().event == adopted
    await _stage(owner, BUDGET_REQUEST)
    allocated = observe().event
    assert allocated and allocated != adopted
    work_clock.seconds = 90
    life._timer.cancel()
    life._save()
    await _settle(owner)
    assert life.work.budget.remaining_s == 510
    assert observe().event == allocated
    await _stage(owner, CANCEL_REQUEST)
    assert observe().event is None


@pytest.mark.asyncio
async def test_completed_edit_keeps_receipt_while_another_save_is_running(project, work_clock):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST)
    read = await _stage(owner, BUDGET_REQUEST)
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
@pytest.mark.parametrize("invalidated", ["reuse", "changed_turn", "changed_work", "reloaded", "disabled"])
async def test_late_target_cannot_be_reinterpreted(project, monkeypatch, invalidated):
    owner, life, _ = project
    await _start(owner)
    read = _say(owner, "那就先把眼前这一步做完吧")
    offer = intent_stage.capture(read.turn)
    assert "stage_adopt" in offer.options
    original = life.work
    if invalidated == "reuse":
        session = owner.manager.session
        owner.manager.session = None
        runtime.session_ended(owner.manager, session)
        owner.manager.session = session
    elif invalidated == "changed_turn":
        _say(owner, "等一下，我想换个想法")
    elif invalidated == "changed_work":
        _say(owner, "/neko cover" if original.kind == "journal" else "/neko journal")
        await life.settle()
    elif invalidated == "reloaded":
        owner.manager._reload_generation = owner.reload_generation + 1
    else:
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
    assert await offer.apply("stage_adopt", {}, "request") is None
    assert not life.writing and not life.work.goal.pending
    assert not HobbyLedger(*life.identity, create=False).saved_stage_goal().pending


@pytest.mark.asyncio
async def test_no_duplicate_or_inferred_stage_edits(project):
    owner, life, _ = project
    await _start(owner, ADOPT_REQUEST)
    read = _say(owner, "这稿下一阶段先留十七分钟")
    first, second = intent_stage.capture(read.turn), intent_stage.capture(read.turn)
    args = {"op": "set", "minutes": 17}
    assert await first.apply("stage_budget", args, "request")
    saved = life.work.budget
    assert saved.minutes == 17
    assert await first.apply("stage_budget", {"op": "clear"}, "request") is None
    assert await second.apply("stage_budget", {"op": "clear"}, "request") is None
    assert await intent_stage.capture(read.turn).apply("stage_cancel", {}, "request") is None
    assert not life.writing and life.work.budget == saved
