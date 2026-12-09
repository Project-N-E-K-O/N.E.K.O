# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""What the host tells her outside a dispatch: the turn check, the list a new
session is given, reports of a restart, late receipts and questions.

The turn check looks at a turn in which she called no task tool. Each test
that reaches the model asserts how often it was asked: once for the check,
and nothing more unless her promise is dispatched (then the dispatch's own
calls follow, as for any dispatch).
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from unittest.mock import AsyncMock

import pytest

from config.prompts.prompts_nekopower_brain import TASK_AGENT_FAILED_NOTICE, TASK_AGENT_FAILED_WHY
from nekopower.host.task_brain import Receipt
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish as stop, usage
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    outbox,
    pick_plugin,
    scripted_runtime,
    wait_status,
    wait_until,
)
from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin

LANGUAGES = ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"]


@pytest.fixture
def server(monkeypatch: Any) -> FakePluginServer:
    return FakePluginServer.install(monkeypatch)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _weather(server: FakePluginServer) -> None:
    async def today(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"sunny in {args.get('city', 'town')}"})

    server.add_plugin(
        plugin(
            "weather",
            "Weather lookups for any city",
            [entry("today", "Today's weather", llm_result_fields=[])],
            keywords=["天气", "weather"],
        ),
        today=today,
    )


def _host(hosts: list[Any], tmp_path: Any, server: Any, llm: FakeDecisionLLM, **kwargs: Any) -> Any:
    host = make_host(tmp_path, server, decision_llm=llm, **kwargs)
    hosts.append(host)
    return host


async def _check(host: Any, user_text: str, reply_text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "zh")
    return await host.check_turn(user_text=user_text, reply_text=reply_text, **kwargs)


def _spoken_answers(lang: str) -> str:
    """How a line she reads out ends for a request for approval: what words can give, then the buttons for the rest."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_BUTTONS_ONLY_TEXT, PERMISSION_OPTION_NAMES

    names = PERMISSION_OPTION_NAMES[lang]
    rest = PERMISSION_BUTTONS_ONLY_TEXT[lang].format(options=f"{names['always']} / {names['session']}")
    return f" ({names['once']} / {names['deny']}){rest}"


# ---------------------------------------------------------------------------
# Turns that are not checked cost nothing
# ---------------------------------------------------------------------------


async def test_switched_off_host_checks_nothing(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "查天气"}])
    host = _host(hosts, tmp_path, server, llm, enabled=lambda: False)

    result = await _check(host, "明天上海天气怎么样", "好的，我去查")

    assert (result.verdict, result.skipped, result.model_calls) == ("skipped", "disabled", 0)
    assert llm.calls == []


@pytest.mark.parametrize("user_text, reply_text", [("", "好的"), ("帮我查天气", ""), ("   ", "  ")])
async def test_a_turn_with_nothing_said_on_one_side_is_not_checked(server, hosts, tmp_path, user_text, reply_text):
    _weather(server)
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, user_text, reply_text)

    assert (result.verdict, result.skipped) == ("skipped", "empty")
    assert llm.calls == []


async def test_with_nothing_that_could_take_a_task_no_turn_is_checked(server, hosts, tmp_path):
    # No plugin and no task agent: whatever she said, nothing could be done about it.
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "订机票"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "帮我订一张去东京的机票", "好的，马上订", external_intent=0.9)

    assert (result.verdict, result.skipped) == ("skipped", "no_capability")
    assert llm.calls == []
    assert await outbox(host) == []


async def test_a_turn_that_does_not_look_like_a_request_is_not_checked(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "x"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "今天好累啊", "辛苦啦，早点休息", external_intent=0.05)

    assert (result.verdict, result.skipped, result.model_calls) == ("skipped", "gate", 0)
    assert llm.calls == []


@pytest.mark.parametrize(
    "user_text, external_intent",
    [
        # The input-time score says it needs something outside the conversation.
        ("帮我订一张去东京的机票", 0.6),
        # No score at all: a turn is never held back for want of one.
        ("帮我订一张去东京的机票", None),
        # A low score, but a plugin keyword in the user's words.
        ("明天天气怎么样", 0.0),
    ],
)
async def test_a_turn_that_looks_like_a_request_costs_one_small_model_call(
    server, hosts, tmp_path, user_text, external_intent
):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "none", "task": ""}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, user_text, "嗯嗯，我在听", external_intent=external_intent)

    assert (result.verdict, result.action, result.model_calls) == ("none", "", 1)
    assert llm.tiers() == ["turn_check"]
    # Nothing follows from "none": no task, no word to her.
    assert await outbox(host) == []
    assert await host.ledger.select(lanlan_name="Lan") == []


# ---------------------------------------------------------------------------
# The four verdicts
# ---------------------------------------------------------------------------


async def test_she_declined_on_purpose_and_nothing_is_done(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "none", "task": ""}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "帮我查一下明天的天气", "不要，自己看窗外嘛", external_intent=0.8)

    assert (result.verdict, result.action) == ("none", "")
    assert server.calls == []
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_a_promise_judged_while_everything_was_stopped_is_not_dispatched(server, hosts, tmp_path, monkeypatch):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "task": "查上海明天的天气"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)
    judge = host.brain._decision.judge_turn

    async def stopped_while_judging(*args, **kwargs):
        verdict = await judge(*args, **kwargs)
        # "Stop everything" comes in while the small model is still at it.
        host.brain.drop_pending_dispatches()
        return verdict

    monkeypatch.setattr(host.brain._decision, "judge_turn", stopped_while_judging)

    result = await _check(host, "帮我查一下上海明天的天气", "好的，我这就去查", external_intent=0.8)

    # A promise from before the stop is not made into work after it.
    assert (result.verdict, result.action, result.skipped, result.receipt) == ("promised", "", "stopped", None)
    assert await host.ledger.select(lanlan_name="Lan") == []
    assert await outbox(host) == []
    assert llm.tiers() == ["turn_check"]
    assert server.calls == []


async def test_a_dispatch_stopped_before_its_first_round_got_going_files_nothing(server, hosts, tmp_path):
    # The first round is a task of its own and starts when the loop gets to
    # it; a stop that comes in between must still reach it.
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)
    original_spawn = host.brain._spawn

    def spawn_then_stop(coro, **kwargs):
        task = original_spawn(coro, **kwargs)
        if getattr(coro, "__name__", "") == "_first_round":
            host.brain.drop_pending_dispatches()
        return task

    host.brain._spawn = spawn_then_stop

    receipt = await host.dispatch("查一下上海明天的天气", lanlan_name="Lan", lang="zh")

    assert (receipt.kind, receipt.reason) == ("no_capability", "stopped")
    assert await host.ledger.select(lanlan_name="Lan") == []
    assert server.calls == []


async def test_both_sentences_are_capped_in_tokens_before_the_model_sees_them(server, hosts, tmp_path):
    from config.nekopower_settings import TURN_CHECK_REPLY_MAX_TOKENS, TURN_CHECK_USER_TEXT_MAX_TOKENS
    from utils.tokenize import count_tokens

    _weather(server)
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)
    long = "天气 " + " ".join(f"词{n}" for n in range(3000))

    await _check(host, long, long, external_intent=0.8)

    user, reply = llm.last("turn_check")[1]["content"].split("\nREPLY: ")
    assert count_tokens(user[len("USER: ") :]) <= TURN_CHECK_USER_TEXT_MAX_TOKENS
    assert count_tokens(reply) <= TURN_CHECK_REPLY_MAX_TOKENS




@pytest.mark.parametrize(("kind", "scope", "user", "reply"), [
    ("unable", "external", "帮我查上海今天的天气。", "我查不了。"),
    ("promised", "external", "帮我查上海今天的天气。", "我一会儿查。"),
    ("promised", "external", "先停一下那份周三样稿。", "我把两份都停掉。"),
    ("claimed_done", "settings", "请关掉字幕。", "已经关了。"),
    ("promised", "builtin", "播放晴天。", "我去播放。"),
    ("promised", "both", "关字幕并查上海今天的天气。", "我去办。"),
])
async def test_turn_check_can_only_queue_a_hud_notice(server, hosts, tmp_path, kind, scope, user, reply):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": kind, "task": user, "scope": scope}])
    host = _host(hosts, tmp_path, server, llm)
    item, _ = await host.ledger.create(
        lanlan_name="Lan", title="周三样稿", dispatch_text="周三样稿", source="dispatch",
    )
    await host.ledger.transition(item.id, "working")

    result = await _check(host, user, reply, external_intent=0.9, user_turn_serial=1)

    assert result.action == "noticed"
    assert result.receipt is None
    assert llm.tiers() == ["turn_check"]
    assert server.calls == []
    assert not server.cancelled
    assert (await host.ledger.get(item.id)).status == "working"
    (notice,) = await outbox(host)
    assert notice.payload["receipt"] == "turn_check_missed"
    assert notice.payload["delivery_mode"] == "silent"
    assert notice.payload["visibility"] == ["hud"]


@pytest.mark.parametrize("lang", LANGUAGES)
async def test_missed_work_notice_is_localized(server, hosts, tmp_path, lang):
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_MISSED_NOTICE

    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "weather tomorrow"}])
    host = _host(hosts, tmp_path, server, llm)

    await host.check_turn(
        lanlan_name="Lan", user_text="weather tomorrow", reply_text="I will check.",
        lang=lang, external_intent=0.9,
    )

    (notice,) = await outbox(host, "receipt")
    assert notice.payload["text"] == TURN_CHECK_MISSED_NOTICE[lang]


async def test_successful_query_is_visible_to_the_judge_without_waking_the_model(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "none"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, "看看 Q7F2 进度。", "Q7F2 在等你确认字体。", external_intent=0.9,
        task_queries=[{"question": "", "id": "Q7F2", "answer": "等待确认字体"}],
    )

    assert result.action == ""
    request = llm.last("turn_check")[-1]["content"]
    assert '"id": "Q7F2"' in request
    assert "等待确认字体" in request
    assert await outbox(host) == []


async def test_missing_model_target_and_legacy_fallback_cannot_run_a_task(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": ""}])
    host = _host(hosts, tmp_path, server, llm)

    uncertain = await _check(host, "做一下那件事。", "好，我去做。", external_intent=0.9)
    legacy = await host.complete_external_turn_check(
        lanlan_name="Lan", verdict="promised", task="查天气", user_text="帮我查上海天气。",
    )

    assert uncertain.skipped == "unclear_target"
    assert legacy.skipped == "notice_only"
    assert server.calls == []
    assert await outbox(host) == []


@pytest.mark.parametrize(("answer", "receipt"), [
    ({"action": "none"}, "needs_confirmation"),
    ({"action": "dispatch", "request": "查北京天气", "target": "北京"}, "needs_confirmation"),
    ({"action": "dispatch", "request": "帮我查上海天气", "target": "北京"}, "needs_confirmation"),
    ({"action": "dispatch", "request": "帮我查上海天气", "target": "上海"}, "accepted"),
])
async def test_chat_dispatch_requires_current_user_evidence(server, hosts, tmp_path, answer, receipt):
    _weather(server)
    llm = FakeDecisionLLM(turn=[answer], fine=[pick_plugin("weather", "today", {"city": "上海"})])
    host = _host(hosts, tmp_path, server, llm)

    result = await host.dispatch(
        "查上海天气", lanlan_name="Lan", user_text="帮我查上海天气", verify_user_request=True,
    )

    assert result.kind == receipt
    if receipt != "accepted":
        assert result.commission_id is None
        assert llm.tiers() == ["turn_check"]
        assert server.calls == []


@pytest.mark.parametrize("use_id", [True, False])
async def test_chat_stop_checks_the_target_against_the_live_ledger(server, hosts, tmp_path, use_id):
    _weather(server)
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)
    tasks = []
    for _ in range(2):
        task, _ = await host.ledger.create(
            lanlan_name="Lan", title="周三样稿", dispatch_text="周三样稿", source="dispatch",
        )
        await host.ledger.transition(task.id, "working")
        tasks.append(task)
    goal = tasks[0].id if use_id else "周三样稿"
    words = f"停掉 {goal}"
    async def authorizes(user_text, proposed_task):
        assert user_text == words
        return "stop", words, goal
    host.brain._decision.verify_chat_task = authorizes

    result = await host.dispatch(words, lanlan_name="Lan", user_text=words, verify_user_request=True)

    assert result.kind == ("stopped" if use_id else "needs_confirmation")
    assert (await host.ledger.get(tasks[0].id)).status == ("cancelled" if use_id else "working")
    assert (await host.ledger.get(tasks[1].id)).status == "working"


async def test_explicit_confirmation_from_the_user_works_without_the_verifier(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "上海"})])
    host = _host(hosts, tmp_path, server, llm)

    result = await host.dispatch(
        "查北京天气", lanlan_name="Lan", user_text="确认派发：查上海天气", verify_user_request=True,
    )

    assert result.kind == "accepted"
    task = await host.ledger.get(result.commission_id)
    assert task.dispatch_text == "查上海天气"
    assert "turn_check" not in llm.tiers()


async def test_chat_without_current_user_input_passes_no_approval(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)

    result = await host.dispatch("查上海天气", lanlan_name="Lan", verify_user_request=True)

    assert result.kind == "needs_confirmation"
    assert llm.tiers() == []
    assert server.calls == []


# ---------------------------------------------------------------------------
# What a new session is told
# ---------------------------------------------------------------------------


async def test_brief_lists_what_is_under_way_and_what_waits_for_the_user(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    queued, _ = await host.ledger.create(lanlan_name="Lan", title="下载电影", dispatch_text="下载电影", source="dispatch")
    working, _ = await host.ledger.create(lanlan_name="Lan", title="整理照片", dispatch_text="整理照片", source="dispatch")
    await host.ledger.transition(working.id, "working")
    waiting, _ = await host.ledger.create(lanlan_name="Lan", title="订餐厅", dispatch_text="订餐厅", source="dispatch")
    await host.ledger.transition(waiting.id, "working")
    await host.ledger.transition(
        waiting.id,
        "waiting_user",
        pending_question=json.dumps({"kind": "report", "question": "订几点的？"}, ensure_ascii=False),
    )
    done, _ = await host.ledger.create(lanlan_name="Lan", title="查天气", dispatch_text="查天气", source="dispatch")
    await host.ledger.transition(done.id, "working")
    await host.ledger.transition(done.id, "done")
    child, _ = await host.ledger.create(
        lanlan_name="Lan", title="子任务", dispatch_text="子任务", source="task_agent", parent_id=working.id
    )
    await host.ledger.transition(child.id, "working")
    other, _ = await host.ledger.create(lanlan_name="Mei", title="别人的事", dispatch_text="别人的事", source="dispatch")

    lines = await host.brief(lanlan_name="Lan", lang="zh")

    # Oldest first; finished tasks, task agents' own task agents and other
    # characters' tasks are left out.
    assert lines == ["- [排队中] 下载电影", "- [进行中] 整理照片", "- [等用户回话] 订餐厅 在等用户回答：订几点的？"]


async def test_a_permission_question_is_told_with_what_it_asks_to_allow(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    waiting, _ = await host.ledger.create(lanlan_name="Lan", title="清理旧文件", dispatch_text="清理旧文件", source="dispatch")
    await host.ledger.transition(waiting.id, "working")
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": "Remove-Item old.txt"},
        "options": ["always", "session", "once", "deny"],
    }
    await host.ledger.transition(waiting.id, "waiting_user", pending_question=json.dumps(question, ensure_ascii=False))

    lines = await host.brief(lanlan_name="Lan", lang="zh")
    answer = await host.query("", lanlan_name="Lan", lang="zh")

    # The command itself, not the name of its category.
    expected = "在等用户回答：运行命令 Remove-Item old.txt (本次允许 / 拒绝)（始终允许 / 仅本会话允许：请点问话上的按钮）"
    assert lines == [f"- [等用户回话] 清理旧文件 {expected}"]
    assert expected in answer.text and "run_command" not in answer.text


def _long_command() -> str:
    """A command far longer than any line or question has room for."""
    return "Remove-Item " + " ".join(f"C:/Users/me/Downloads/old-file-{n}.tmp" for n in range(400)) + " -Recurse -Force"


def _full_length_title() -> str:
    from config.nekopower_settings import COMMISSION_TITLE_MAX_TOKENS
    from utils.tokenize import count_tokens, truncate_to_tokens

    title = truncate_to_tokens("清理下载文件夹里的旧文件" * 8, COMMISSION_TITLE_MAX_TOKENS)
    assert count_tokens(title) == COMMISSION_TITLE_MAX_TOKENS
    return title


@pytest.mark.parametrize("lang", LANGUAGES)
async def test_a_long_command_gives_way_in_a_line_and_the_answers_stay(server, hosts, tmp_path, lang):
    from config.nekopower_settings import QUERY_PERMISSION_ROW_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_DETAIL_CUT_MARK, PERMISSION_OPTION_NAMES
    from utils.tokenize import count_tokens

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    title = _full_length_title()
    waiting, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
    await host.ledger.transition(waiting.id, "working")
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": _long_command()},
        "options": ["always", "session", "once", "deny"],
    }
    await host.ledger.transition(waiting.id, "waiting_user", pending_question=json.dumps(question))

    (brief_line,) = await host.brief(lanlan_name="Lan", lang=lang)
    answer = await host.query("", lanlan_name="Lan", lang=lang)
    (query_line,) = [line for line in answer.text.splitlines() if line.startswith("- ")]

    for line in (brief_line, query_line):
        assert count_tokens(line) <= QUERY_PERMISSION_ROW_MAX_TOKENS
        # The cut is said, and it is in the middle of the command: how the
        # command begins and how it ends are both still there.
        assert PERMISSION_DETAIL_CUT_MARK[lang] in line
        assert "Remove-Item C:/Users" in line and "-Recurse -Force" in line
        # Every answer on offer is still there, after the command: those words can give, and the
        # buttons for always and this session.
        for name in PERMISSION_OPTION_NAMES[lang].values():
            assert name in line
        assert line.endswith(_spoken_answers(lang))


@pytest.mark.parametrize("lang", LANGUAGES)
def test_every_kind_of_permission_keeps_its_answers_in_a_line_of_full_length(lang):
    """The longest title there can be, the status word of a waiting commission,
    the longest words of every kind of permission and a command that does not
    fit: only the command gives way, the answers on offer all stay.

    It holds because a title is cut to ``COMMISSION_TITLE_MAX_TOKENS`` when
    the commission is made (only top-level commissions are listed); a larger
    cap, longer words or another answer to offer would show up here first.
    """
    from types import SimpleNamespace

    from config.nekopower_settings import QUERY_PERMISSION_ROW_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_CATEGORY_TEXTS,
        PERMISSION_OPTION_NAMES,
        QUERY_TEXTS,
    )
    from nekopower.host.task_brain import status_word, waiting_row
    from utils.tokenize import count_tokens

    title = _full_length_title()
    status = status_word("waiting_user", lang)
    frame = QUERY_TEXTS[lang]["asked"]
    # The line of a query and the line of a brief.
    heads = (f"- {title} ({status})", f"- [{status}] {title}")
    for category in PERMISSION_CATEGORY_TEXTS[lang]:
        question = {
            "kind": "permission",
            "category": category,
            "detail": {"command": _long_command()},
            "options": ["always", "session", "once", "deny"],
        }
        commission = SimpleNamespace(question=lambda question=question: question)
        for head in heads:
            line = waiting_row(head, commission, frame, lang)
            assert count_tokens(line) <= QUERY_PERMISSION_ROW_MAX_TOKENS, (category, head)
            assert line.startswith(head), (category, head)
            assert line.endswith(_spoken_answers(lang)), (category, head)


@pytest.mark.parametrize("lang", LANGUAGES)
async def test_a_query_answer_lists_whole_lines_and_says_how_many_it_left_out(server, hosts, tmp_path, lang):
    from config.nekopower_settings import QUERY_RESULT_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_OPTION_NAMES, QUERY_TEXTS
    from utils.tokenize import count_tokens

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": _long_command()},
        "options": ["always", "session", "once", "deny"],
    }
    for number in range(6):
        title = f"{_full_length_title()[:-2]}{number}"
        waiting, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
        await host.ledger.transition(waiting.id, "working")
        await host.ledger.transition(waiting.id, "waiting_user", pending_question=json.dumps(question))

    answer = await host.query("", lanlan_name="Lan", lang=lang)

    lines = answer.text.splitlines()
    rows = [line for line in lines if line.startswith("- ")]
    assert count_tokens(answer.text) <= QUERY_RESULT_MAX_TOKENS
    # Six lines of about 120 tokens do not fit in 400. Those that are listed
    # are whole, each with every answer on offer; the rest are counted.
    assert 1 <= len(rows) < 6
    for row in rows:
        for name in PERMISSION_OPTION_NAMES[lang].values():
            assert name in row
        assert row.endswith(_spoken_answers(lang))
    assert lines[-1] == QUERY_TEXTS[lang]["more"].format(count=6 - len(rows))


def test_lines_that_fit_are_left_as_they_are_and_a_heading_left_alone_is_dropped():
    from config.prompts.prompts_nekopower_brain import QUERY_TEXTS
    from nekopower.host.task_brain import whole_lines_within
    from utils.tokenize import count_tokens

    lines = ["Under way:", "- one", "Recently finished:", "- " + "word " * 300]

    assert whole_lines_within(lines[:2], 400, "{count} more not listed.") == lines[:2]
    # The long last line does not fit; its heading says nothing on its own.
    assert whole_lines_within(lines, 50, "{count} more not listed.") == ["Under way:", "- one", "1 more not listed."]
    # Whatever the budget, what comes back fits in it with the count line.
    many = ["Under way:", *(f"- task number {n} " + "word " * (n % 7 + 30) for n in range(30))]
    for budget in range(20, 260):
        kept = whole_lines_within(many, budget, "{count} more not listed.")
        assert count_tokens(chr(10).join(kept)) <= budget, budget
        assert kept[-1].endswith("more not listed.")
    # The line that says how many were left out exists in every language.
    assert {lang for lang, words in QUERY_TEXTS.items() if "{count}" in words.get("more", "")} == set(LANGUAGES)


async def test_a_line_of_another_kind_of_question_keeps_the_ordinary_cap(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_ROW_MAX_TOKENS
    from utils.tokenize import count_tokens

    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    waiting, _ = await host.ledger.create(lanlan_name="Lan", title="订餐厅", dispatch_text="订餐厅", source="dispatch")
    await host.ledger.transition(waiting.id, "working")
    question = {"kind": "report", "question": "订几点的？" + "七点还是九点？" * 200}
    await host.ledger.transition(waiting.id, "waiting_user", pending_question=json.dumps(question, ensure_ascii=False))

    (line,) = await host.brief(lanlan_name="Lan", lang="zh")

    assert line.startswith("- [等用户回话] 订餐厅 在等用户回答：订几点的？")
    assert count_tokens(line) == QUERY_ROW_MAX_TOKENS


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_mark_of_a_cut_fits_in_the_least_room_a_command_is_given(lang):
    from config.nekopower_settings import PERMISSION_SUBJECT_MIN_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_DETAIL_CUT_MARK
    from utils.tokenize import count_tokens

    # With less room than the mark takes, the cut would fall back to a silent one.
    assert set(PERMISSION_DETAIL_CUT_MARK) == set(LANGUAGES)
    assert count_tokens(PERMISSION_DETAIL_CUT_MARK[lang]) + 8 <= PERMISSION_SUBJECT_MIN_TOKENS


def test_a_short_line_budget_still_quotes_the_command_with_the_mark():
    from config.nekopower_settings import PERMISSION_SUBJECT_MIN_TOKENS
    from nekopower.host.reports import describe_permission
    from utils.tokenize import count_tokens

    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": _long_command()},
        "options": ["always", "session", "once", "deny"],
    }

    # No room at all: the command still gets its least, and says that it is cut.
    line = describe_permission(question, "zh", max_tokens=0)

    assert "中间省略" in line and line.endswith("(始终允许 / 仅本会话允许 / 本次允许 / 拒绝)")
    assert line.startswith("运行命令 Remove-Item")
    assert count_tokens(line) <= PERMISSION_SUBJECT_MIN_TOKENS + 30
    # A command that fits is quoted whole, without a mark.
    short = describe_permission({**question, "detail": {"command": "dir"}}, "zh", max_tokens=40)
    assert short == "运行命令 dir (始终允许 / 仅本会话允许 / 本次允许 / 拒绝)"


async def test_brief_is_empty_with_nothing_under_way_or_when_switched_off(server, hosts, tmp_path):
    switch = {"on": True}
    host = _host(hosts, tmp_path, server, FakeDecisionLLM(), enabled=lambda: switch["on"])

    assert await host.brief(lanlan_name="Lan", lang="zh") == []

    commission, _ = await host.ledger.create(lanlan_name="Lan", title="下载电影", dispatch_text="下载电影", source="dispatch")
    switch["on"] = False

    assert await host.brief(lanlan_name="Lan", lang="zh") == []


async def test_brief_asks_no_model_and_stays_within_its_limits(server, hosts, tmp_path):
    from config.nekopower_settings import QUERY_LEDGER_ROWS, QUERY_ROW_MAX_TOKENS
    from utils.tokenize import count_tokens

    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)
    for number in range(QUERY_LEDGER_ROWS + 5):
        title = f"任务{number} " + " ".join(f"词{n}" for n in range(400))
        await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")

    lines = await host.brief(lanlan_name="Lan", lang="zh")

    assert llm.calls == []
    assert len(lines) == QUERY_LEDGER_ROWS
    assert all(count_tokens(line) <= QUERY_ROW_MAX_TOKENS for line in lines)


# ---------------------------------------------------------------------------
# A restart of the host, late receipts, questions
# ---------------------------------------------------------------------------


async def test_what_a_restart_cut_off_is_reported_with_her_next_turn(server, tmp_path):
    first = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    plugin_task, _ = await first.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch", lang="zh"
    )
    await first.ledger.transition(plugin_task.id, "working", route="plugin", plugin_id="weather", entry_id="today")
    agent_task, _ = await first.ledger.create(
        lanlan_name="Lan", title="sort the photos", dispatch_text="sort the photos", source="dispatch", lang="en"
    )
    await first.ledger.transition(agent_task.id, "working", route="task_agent")
    child, _ = await first.ledger.create(
        lanlan_name="Lan", title="child", dispatch_text="child", source="task_agent", parent_id=agent_task.id
    )
    await first.ledger.transition(child.id, "working", route="task_agent")
    quiet, _ = await first.ledger.create(
        lanlan_name="Lan", title="quiet", dispatch_text="quiet", source="dispatch", delivery="silent"
    )
    await first.ledger.transition(quiet.id, "working", route="plugin")
    # The process ends without a shutdown.
    await first.ledger.close()

    second = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    try:
        from config.prompts.prompts_nekopower_brain import TASK_AGENT_FAILED_FALLBACK_EN

        reports = {item.payload["task_id"]: item.payload for item in await outbox(second, "task_result")}
        expected_fallback = TASK_AGENT_FAILED_FALLBACK_EN["hostRestart"]

        # Her own tasks that are not silent; never a task agent's own task agent.
        assert set(reports) == {plugin_task.id, agent_task.id}
        assert reports[plugin_task.id]["summary"] == "喵能力中途重启了，这件事没有办完。"
        assert reports[agent_task.id]["summary"] == "NekoPower restarted in the middle of this, so it was not finished."
        for task_id, channel in ((plugin_task.id, "user_plugin"), (agent_task.id, "task_agent")):
            payload = reports[task_id]
            assert (payload["status"], payload["success"], payload["channel"]) == ("failed", False, channel)
            # With her next turn: no model call of its own is spent on it.
            assert payload["delivery_mode"] == "passive"
            # HUD receives structured ui_notice + single-language English fallback regardless of commission.lang.
            assert payload["text"] == expected_fallback
            assert payload["error_message"] == expected_fallback
            assert payload["ui_notice"] == {
                "parts": [{"key": "agent.hudNotice.taskFailed.hostRestart", "fallback": expected_fallback}]
            }
        for commission in (plugin_task, agent_task, child, quiet):
            assert (await second.ledger.get(commission.id)).status == "failed"
    finally:
        await second.shutdown()


@pytest.mark.parametrize(
    "kind, delivery",
    [
        ("accepted", "passive"),
        ("told", "passive"),
        ("answered", "passive"),
        ("stopped", "passive"),
        ("nothing_active", "passive"),
        ("no_capability", "proactive"),
        ("duplicate", "proactive"),
        ("ambiguous", "proactive"),
        ("unclear_answer", "proactive"),
    ],
)
async def test_a_late_receipt_wakes_her_only_when_she_has_to_act(server, hosts, tmp_path, kind, delivery):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    await host.reporter.receipt("Lan", kind=kind, text="the conclusion")

    (item,) = await outbox(host, "receipt")
    assert (item.payload["receipt"], item.payload["delivery_mode"]) == (kind, delivery)


def test_a_permission_question_names_what_is_asked_and_the_answers():
    from nekopower.host.reports import render_question

    question = {
        "kind": "permission",
        "category": "run_command",
        "key": None,
        "detail": {"tool": "pwsh", "command": "Remove-Item old.txt"},
        "options": ["always", "session", "once", "deny"],
    }

    assert render_question("整理下载文件夹", question, "zh") == (
        "「整理下载文件夹」要先得到用户批准才能继续：运行命令 Remove-Item old.txt。请转告用户，可以回答："
        # Typed or said, an answer allows once at most: always and this session are the buttons'.
        "本次允许 / 拒绝（始终允许 / 仅本会话允许：请点问话上的按钮）。用户回答后，用任务派发工具把回答交回来。"
    )


def test_a_category_that_asks_every_time_names_only_the_two_answers_it_offers():
    from nekopower.host.reports import render_question

    question = {"kind": "permission", "category": "browser", "detail": {}, "options": ["once", "deny"]}

    text = render_question("look it up", question, "en")

    assert "operate the browser" in text
    assert "possible answers: allow this once / deny." in text
    assert "always allow" not in text and "this session" not in text


@pytest.mark.parametrize(
    "category, detail, key, expected",
    [
        ("outside_write", {"path": "D:/notes.txt"}, None, "write the file D:/notes.txt outside the working directory"),
        ("keyboard_mouse", {"title": "Keyboard and mouse"}, None, "operate the keyboard and the mouse"),
        ("mcp_server", {"title": "notes: search"}, "notes", "use the MCP server notes"),
        ("plugin_entry", {"title": "Memos: purge"}, None, "call Memos: purge"),
        ("something_new", {"tool": "frobnicate"}, None, "use frobnicate"),
    ],
)
def test_what_a_permission_question_is_about(category, detail, key, expected):
    from nekopower.host.reports import render_question

    question = {"kind": "permission", "category": category, "key": key, "detail": detail, "options": ["once", "deny"]}

    assert expected in render_question("task", question, "en")


def test_questions_of_a_task_agent_and_a_confirmation_read_as_sentences():
    from nekopower.host.reports import render_question

    asked = {
        "kind": "questions",
        "questions": [
            {"question": "按月份还是按地点分？", "options": [{"label": "月份"}, {"label": "地点"}]},
            {"question": "要不要删掉重复的？"},
        ],
    }
    report = {"kind": "report", "question": "订几点的？", "details": "只剩七点和九点"}
    confirmation = {"kind": "confirmation", "question": "真的删掉 3 条备忘吗？"}

    assert render_question("整理照片", asked, "zh") == (
        "「整理照片」有问题要问用户：1. 按月份还是按地点分？（选项：月份 / 地点） 2. 要不要删掉重复的？ "
        "请转告用户；用户回答后，用任务派发工具把回答交回来。"
    )
    assert "订几点的？ 只剩七点和九点" in render_question("订餐厅", report, "zh")
    assert render_question("清理备忘", confirmation, "zh").startswith("「清理备忘」需要用户确认：真的删掉 3 条备忘吗？")


@pytest.mark.parametrize("lang", LANGUAGES)
def test_a_question_is_rendered_in_every_language_within_its_budget(lang):
    from config.nekopower_settings import QUESTION_TEXT_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_DETAIL_CUT_HINT,
        PERMISSION_DETAIL_CUT_MARK,
        PERMISSION_OPTION_NAMES,
        QUESTION_TEXTS,
    )
    from nekopower.host.reports import render_question
    from utils.tokenize import count_tokens

    question = {
        "kind": "permission",
        "category": "run_command",
        "detail": {"command": _long_command()},
        "options": ["always", "session", "once", "deny"],
    }
    title = _full_length_title()

    text = render_question(title, question, lang)

    assert title in text
    assert count_tokens(text) <= QUESTION_TEXT_MAX_TOKENS
    # A command too long to quote loses its middle, and the sentence says so.
    # What comes after it is whole: every answer on offer, the instruction
    # to hand the answer back, and where the user can read the command whole.
    assert PERMISSION_DETAIL_CUT_MARK[lang] in text
    assert "Remove-Item C:/Users" in text and "-Recurse -Force" in text
    for name in PERMISSION_OPTION_NAMES[lang].values():
        assert name in text
    closing = QUESTION_TEXTS[lang]["permission"].split("{options}")[1]
    assert len(closing) > 10 and text.endswith(closing + " " + PERMISSION_DETAIL_CUT_HINT[lang])
    short = render_question(title, {**question, "detail": {"command": "dir"}}, lang)
    assert PERMISSION_DETAIL_CUT_MARK[lang] not in short
    assert PERMISSION_DETAIL_CUT_HINT[lang] not in short and short.endswith(closing)
    for name in PERMISSION_OPTION_NAMES[lang].values():
        assert name in short


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize(
    "detail",
    [
        {"path": "LONG", "content_to": "LONG", "direction": "content"},
        {"path": "LONG", "content_to": "model"},
        {"path": "notes.txt", "content_to": "LONG"},
    ],
)
def test_a_cut_delivery_question_keeps_room_for_where_to_read_it_whole(lang, detail):
    from config.nekopower_settings import QUESTION_TEXT_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_DETAIL_CUT_HINT, QUESTION_TEXTS
    from nekopower.host.reports import render_question
    from utils.tokenize import count_tokens

    long = _long_command()
    question = {
        "kind": "permission",
        "category": "managed_delivery",
        "detail": {key: long if value == "LONG" else value for key, value in detail.items()},
        "options": ["always", "session", "once", "deny"],
    }

    text = render_question(_full_length_title(), question, lang)

    # The quoted parts give way to the hint; the cap takes nothing.
    closing = QUESTION_TEXTS[lang]["permission"].split("{options}")[1]
    assert count_tokens(text) <= QUESTION_TEXT_MAX_TOKENS
    assert text.endswith(closing + " " + PERMISSION_DETAIL_CUT_HINT[lang])


async def test_a_stored_question_carries_its_sentence_in_the_commissions_language(server, hosts, tmp_path):
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    commission, _ = await host.ledger.create(
        lanlan_name="Lan", title="整理照片", dispatch_text="整理照片", source="dispatch", lang="zh-TW"
    )
    question = {"kind": "report", "question": "按月份還是按地點分？"}

    await host.reporter.question(commission, question)

    (item,) = await outbox(host, "question")
    assert item.payload["question"] == question
    assert item.payload["text"] == "「整理照片」有問題要問使用者：按月份還是按地點分？ 請轉告使用者；使用者回答後，用任務派發工具把回答交回來。"
    assert item.payload["delivery_mode"] == "proactive"


# ---------------------------------------------------------------------------
# What the user allowed for a session ends with the commission
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ended", ["done", "failed", "cancelled"])
async def test_a_session_answer_is_forgotten_when_its_commission_ends(hosts, tmp_path, ended):
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    hosts.append(host)
    asked: list[str] = []

    async def asker(commission_id: str, ask: Any) -> str:
        asked.append(commission_id)
        return "session"

    host.permissions.set_asker(asker)
    ending, _ = await host.ledger.create(lanlan_name="Lan", title="a", dispatch_text="a", source="dispatch")
    other, _ = await host.ledger.create(lanlan_name="Lan", title="b", dispatch_text="b", source="dispatch")
    for commission in (ending, other):
        await host.ledger.transition(commission.id, "working", route="task_agent")
        assert (await host.permissions.check(commission.id, "run_command")).allow
    assert host.permissions.session_grants(ending.id) == {("run_command", None)}

    assert (await host.ledger.transition(ending.id, ended, reason="over")).applied

    # Its own answer is gone; the other commission, still under way, keeps its.
    assert host.permissions.session_grants(ending.id) == frozenset()
    assert host.permissions.session_grants(other.id) == {("run_command", None)}
    assert asked == [ending.id, other.id]


async def test_a_session_answer_lasts_while_its_commission_is_blocked(hosts, tmp_path):
    # It lasts the whole commission (owner, 2026-11-13): taken up again after
    # being stuck, its task agent is not asked again.
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM())
    hosts.append(host)
    asked: list[str] = []

    async def asker(commission_id: str, ask: Any) -> str:
        asked.append(commission_id)
        return "session"

    host.permissions.set_asker(asker)
    commission, _ = await host.ledger.create(lanlan_name="Lan", title="a", dispatch_text="a", source="dispatch")
    await host.ledger.transition(commission.id, "working", route="task_agent")
    assert (await host.permissions.check(commission.id, "run_command")).allow

    assert (await host.ledger.transition(commission.id, "blocked", reason="stuck")).applied
    assert host.permissions.session_grants(commission.id) == {("run_command", None)}
    assert (await host.ledger.transition(commission.id, "working", reason="taken up again")).applied

    assert (await host.permissions.check(commission.id, "run_command")).allow
    assert asked == [commission.id]


# ---------------------------------------------------------------------------
# Counting a task agent's model requests
# ---------------------------------------------------------------------------


def _task_agent_host(hosts: list[Any], tmp_path: Any, llm: ScriptedLLM, **kwargs: Any) -> Any:
    kwargs.setdefault("runtime_factory", scripted_runtime(lambda spec: llm))
    host = make_host(
        tmp_path,
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        **kwargs,
    )
    hosts.append(host)
    return host


def _report_ready(summary: str) -> list[Any]:
    return [call("report", {"status": "ready", "summary": summary}), usage(100), stop("tool_calls")]


async def test_each_model_request_of_a_task_agent_is_counted_once(hosts, tmp_path):
    counted: list[str] = []

    async def meter(commission_id: str) -> bool:
        counted.append(commission_id)
        return True

    llm = ScriptedLLM([[call("todo_write", {"todos": []}), usage(100), stop("tool_calls")], _report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "done")

    assert counted == [receipt.commission_id] * len(llm.requests) == [receipt.commission_id] * 2


async def test_a_task_agent_whose_quota_is_used_up_fails_and_she_is_told(hosts, tmp_path):
    async def meter(commission_id: str) -> bool:
        return False

    llm = ScriptedLLM([[call("todo_write", {"todos": []}), usage(100), stop("tool_calls")], _report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="ja")
    failed = await wait_status(host, receipt.commission_id, "failed")

    assert failed.status_reason == "the task agent's model ran out of quota"
    (report,) = await outbox(host, "task_result")
    assert (report.payload["status"], report.payload["success"]) == ("failed", False)
    # She is told in English, as a model is told what happened, whatever her dialogue's
    # language. Not at once but later (passive: the user's next turn in a text chat, the next
    # session swap in a voice chat), so she says nothing of her own for it; and
    # nothing is shown, neither on the HUD nor in the chat (the frontend has its own notice
    # of the quota).
    said = TASK_AGENT_FAILED_NOTICE.format(why=TASK_AGENT_FAILED_WHY["quota"])
    assert report.payload["summary"] == report.payload["error_message"] == report.payload["text"] == said
    assert (report.payload["delivery_mode"], report.payload["visibility"]) == ("passive", [])
    assert failed.result_summary == said
    # Neither what she is told nor what she reads when she asks names a period or a price;
    # what she is told says the quota is short for now, and what would let the task be
    # dispatched again.
    for word in ("free", "daily", "day", "today", "tomorrow"):
        assert word not in said.lower().split() and word not in failed.status_reason.split()
    assert "out of quota for now" in said
    assert said.endswith("once the quota is refreshed, or once the user switches the task agent to another API.")
    # Not one request went out for it: nothing of it is done.
    assert "did not start on it" in said and "may already be done" not in said
    # Counted before the first prompt: not one request went to the model,
    # and the session started for it is closed.
    assert llm.requests == []
    await wait_until(lambda: not host.task_agents._runtime.core._sessions, what="the session being closed")
    # Released on the host once its close comes back, a moment after the
    # runtime has let it go.
    await wait_until(lambda: host.task_agents.running == [], what="the session being released on the host")


@pytest.mark.parametrize("quota", [True, False])
async def test_the_main_server_takes_a_quota_failure_without_waking_her_or_showing_it(
    hosts, tmp_path, monkeypatch, quota
):
    from unittest.mock import AsyncMock, MagicMock

    from app import main_server
    from app.agent_server import nekopower_mount

    async def meter(commission_id: str) -> bool:
        return not quota

    def broken(on_event: Any, callbacks: Any) -> Any:
        raise RuntimeError("the runtime process could not be created")

    extra = {} if quota else {"runtime_factory": broken}
    host = _task_agent_host(hosts, tmp_path, ScriptedLLM([_report_ready("done")]), task_agent_meter=meter, **extra)
    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="ja")
    await wait_status(host, receipt.commission_id, "failed")
    (row,) = await outbox(host, "task_result")

    # As the agent server hands it on, and as the main server takes it.
    sent: list[dict[str, Any]] = []

    async def hand_on(event: dict[str, Any]) -> bool:
        sent.append(event)
        return True

    monkeypatch.setattr(nekopower_mount, "_send_main_event", hand_on)
    assert await nekopower_mount.send_report(row)
    mgr = MagicMock()
    mgr.render_chat_blocks = AsyncMock(return_value=True)
    mgr.websocket.send_json = AsyncMock()
    monkeypatch.setattr("app.main_server.character_runtime._get_session_manager", lambda name: mgr)
    monkeypatch.setattr("app.main_server.character_runtime._is_websocket_connected", lambda ws: True)
    await main_server._handle_agent_event(sent[0])

    shown = [
        frame.args[0]["text"]
        for frame in mgr.websocket.send_json.await_args_list
        if frame.args and isinstance(frame.args[0], dict) and frame.args[0].get("type") == "agent_notification"
    ]
    mgr.render_chat_blocks.assert_not_called()
    if quota:
        # Kept for later (passive): she is not woken for it, and nothing is shown.
        ((callback,), _) = mgr.enqueue_agent_callback.call_args
        assert callback["summary"] == TASK_AGENT_FAILED_NOTICE.format(why=TASK_AGENT_FAILED_WHY["quota"])
        mgr.submit_proactive_callback.assert_not_called()
        assert shown == []
    else:
        # Any other failure of the host's: she is told at once, and the HUD shows it in her language.
        mgr.enqueue_agent_callback.assert_not_called()
        mgr.submit_proactive_callback.assert_called_once()
        assert shown == [row.payload["text"]] and row.payload["text"] != row.payload["summary"]


async def test_a_silent_commission_whose_quota_runs_out_is_reported_neither_now_nor_later(hosts, tmp_path):
    async def meter(commission_id: str) -> bool:
        return False

    host = _task_agent_host(hosts, tmp_path, ScriptedLLM([_report_ready("done")]), task_agent_meter=meter)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan",
        title="sort the photos",
        dispatch_text="sort the photos",
        source="dispatch",
        route="task_agent",
        delivery="silent",
    )

    await host.task_agents.submit(commission)

    failed = await wait_status(host, commission.id, "failed")
    assert failed.status_reason == "the task agent's model ran out of quota"
    # Kept for later is not louder than silent: there is no report to keep.
    assert await outbox(host, "task_result") == []


async def test_a_report_whose_shown_words_are_empty_shows_its_summary(hosts, tmp_path):
    host = _task_agent_host(hosts, tmp_path, ScriptedLLM([]))
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort the photos", dispatch_text="sort the photos", source="dispatch"
    )

    _kind, payload = host.reporter.task_result_report(
        commission, channel="task_agent", success=False, summary="told", shown="", status="failed"
    )

    # The main server hands her nothing of a report without text.
    assert payload["text"] == payload["summary"] == "told"
    assert "visibility" not in payload


async def test_the_quota_running_out_midway_stops_the_task_agent_after_that_request(hosts, tmp_path):
    left = [True, True, False]

    async def meter(commission_id: str) -> bool:
        return left.pop(0) if left else False

    step = [call("todo_write", {"todos": []}), usage(100), stop("tool_calls")]
    llm = ScriptedLLM([step, step, step, _report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")
    failed = await wait_status(host, receipt.commission_id, "failed")

    assert failed.status_reason == "the task agent's model ran out of quota partway through"
    (report,) = await outbox(host, "task_result")
    # It had made requests of its own: she is told part of it may be done, so that when she
    # dispatches it again it goes on from there; as quietly as when it never started.
    said = TASK_AGENT_FAILED_NOTICE.format(why=TASK_AGENT_FAILED_WHY["quota_run"])
    assert report.payload["summary"] == report.payload["text"] == failed.result_summary == said
    assert "part of it may already be done" in said and said.endswith("rather than start over.")
    assert "out of quota for now" in said
    assert "once the quota is refreshed, or once the user switches the task agent to another API" in said
    for word in ("free", "daily", "day", "today", "tomorrow"):
        assert word not in said.lower().split() and word not in failed.status_reason.split()
    assert (report.payload["delivery_mode"], report.payload["visibility"]) == ("passive", [])
    # The first request was paid for before it was sent, the second as its
    # usage came in; the third found nothing left. The request already under
    # way when that was found may still have gone out, and nothing after it.
    assert left == []
    assert 3 <= len(llm.requests) <= 4


async def test_a_task_taken_up_again_while_there_is_still_no_quota_is_still_said_to_be_partly_done(hosts, tmp_path):
    left = [True, True, False]

    async def meter(commission_id: str) -> bool:
        return left.pop(0) if left else False

    step = [call("todo_write", {"todos": []}), usage(100), stop("tool_calls")]
    llm = ScriptedLLM([step, step, step, _report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)
    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "failed")
    await wait_until(lambda: receipt.commission_id not in host.task_agents._sessions, what="the session being released")
    sent = len(llm.requests)

    # The user has it go on at once, and there is still no quota: not one request goes out.
    await host.task_agents.tell(receipt.commission_id, "go on with the rest")

    async def reported_again() -> bool:
        return len(await outbox(host, "task_result")) == 2

    await wait_until(reported_again, what="the second failure being reported")
    again = (await outbox(host, "task_result"))[-1]
    failed = await host.ledger.get(receipt.commission_id)
    # Part of it was done the first time: neither what she is told now nor what she reads
    # when she asks says it never started.
    said = TASK_AGENT_FAILED_NOTICE.format(why=TASK_AGENT_FAILED_WHY["quota_run"])
    assert again.payload["summary"] == failed.result_summary == said
    assert failed.status_reason == "the task agent's model ran out of quota partway through"
    assert (again.payload["delivery_mode"], again.payload["visibility"]) == ("passive", [])
    assert len(llm.requests) == sent


async def test_a_task_agent_stopped_while_its_first_request_is_counted_gets_no_work(hosts, tmp_path, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="nekopower.host.task_agents")
    llm = ScriptedLLM([_report_ready("done")])
    holder: dict[str, Any] = {}

    closes: list[str] = []

    async def meter(commission_id: str) -> bool:
        runtime = holder["host"].task_agents._runtime
        close = runtime.close

        async def counted_close(session_id: str) -> None:
            closes.append(session_id)
            await close(session_id)

        runtime.close = counted_close
        # The user stops it while the quota file is being written.
        await holder["host"].abort(commission_id)
        return True

    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)
    holder["host"] = host

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "cancelled")
    await wait_until(lambda: not host.task_agents._runtime.core._sessions, what="the session being closed")
    await host.task_agents.settle()

    assert llm.requests == []
    # The stop is seen before the prompt is sent, not as a prompt that fails
    # on a session already closed.
    assert not [record for record in caplog.records if "starting a task agent" in record.getMessage()]
    # Nor is the session the stop closed closed a second time (a
    # runtime in its own process answers that with an error).
    assert closes == [receipt.commission_id]
    events = await host.ledger.events(receipt.commission_id)
    assert [event for event in events if event.type == "error"] == []


async def test_what_the_user_added_while_a_task_agent_came_up_stays_when_the_quota_is_used_up(hosts, tmp_path):
    holder: dict[str, Any] = {}

    async def meter(commission_id: str) -> bool:
        # The user adds to the task while its session is being set up.
        assert await holder["host"].task_agents.tell(commission_id, "顺便把重复的删掉")
        return False

    llm = ScriptedLLM([_report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)
    holder["host"] = host

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")
    await wait_status(host, receipt.commission_id, "failed")
    await wait_until(lambda: not host.task_agents._runtime.core._sessions, what="the session being closed")
    # Until its session has been released on the host as well: that is
    # where the notes of a commission that is not queued would be dropped.
    await wait_until(lambda: receipt.commission_id not in host.task_agents._sessions, what="the session being released")
    await host.task_agents.settle()

    # Kept for when it is taken up again, as when the quota ran out before
    # anything was started.
    assert host.task_agents._carried.get(receipt.commission_id) == ["顺便把重复的删掉"]


async def test_a_meter_that_cannot_count_does_not_stop_the_work(hosts, tmp_path):
    async def meter(commission_id: str) -> bool:
        raise RuntimeError("quota file locked")

    llm = ScriptedLLM([_report_ready("done")])
    host = _task_agent_host(hosts, tmp_path, llm, task_agent_meter=meter)

    receipt = await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")

    assert (await wait_status(host, receipt.commission_id, "done", "failed")).status == "done"


# ---------------------------------------------------------------------------
# Compatibility with persisted follow-up events
# ---------------------------------------------------------------------------


async def test_outbox_sender_drops_expired_self_settings_turn_check_rows(server, hosts, tmp_path):
    import time
    from nekopower.host.outbox import OutboxSender

    now = time.time()
    llm = FakeDecisionLLM()
    host = _host(hosts, tmp_path, server, llm)
    await host.brain._reporter.self_settings_turn_check(
        "Lan",
        event_id="ev-stale",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的",
        created_at=now - 65.0,
    )
    await host.brain._reporter.self_settings_turn_check(
        "Lan",
        event_id="ev-fresh",
        verdict="promised",
        task="打开字幕",
        user_text="帮我打开字幕",
        reply_text="好的",
        created_at=now - 5.0,
    )

    sent_ids: list[str] = []

    async def _send(item: Any) -> bool:
        sent_ids.append(item.payload["event_id"])
        return True

    sender = OutboxSender(host.ledger, send=_send, clock=time.time)
    delivered = await sender.flush()
    assert delivered == 1
    assert sent_ids == ["ev-fresh"]
    assert await outbox(host, "self_settings_turn_check") == []


async def test_outbox_sender_drops_expired_builtin_handoffs_and_delivered_ones(server, hosts, tmp_path):
    import time
    from nekopower.host.outbox import OutboxSender

    now = time.time()
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    await host.brain._reporter.builtin_turn_check(
        "Lan", event_id="ev-old", verdict="promised", lang="zh", user_turn_serial=1, created_at=now - 65.0,
    )
    await host.brain._reporter.builtin_turn_check(
        "Lan", event_id="ev-new", verdict="promised", lang="zh", user_turn_serial=2, created_at=now - 5.0,
    )
    sent: list[str] = []

    async def _send(item: Any) -> bool:
        sent.append(item.payload["event_id"])
        return True

    assert await OutboxSender(host.ledger, send=_send, clock=time.time).flush() == 1
    assert sent == ["ev-new"]
    # Delivered rows are dropped, not kept as sent.
    assert await outbox(host, "builtin_turn_check") == []


async def test_r3_10_outbox_drops_self_settings_turn_check_row_after_delivery_without_retaining_text(
    server, hosts, tmp_path
):
    from contextlib import closing
    import sqlite3
    import time

    from nekopower.host.outbox import OutboxSender

    _weather(server)
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    now = time.time()
    item_id = await host.reporter.self_settings_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="PRIVATE_USER_TEXT_R3_10",
        reply_text="PRIVATE_REPLY_TEXT_R3_10",
        lang="zh",
        event_id="ev-r3-10-drop",
        created_at=now,
    )

    assert host.ledger.path is not None

    # First delivery fails -> row MUST remain pending in SQLite for retry.
    sender = OutboxSender(host.ledger, clock=time.time)
    try:
        sender._send = lambda item: asyncio.sleep(0, result=False)
        assert await sender.flush() == 0
        with closing(sqlite3.connect(host.ledger.path)) as conn:
            pending_count = conn.execute("SELECT COUNT(*) FROM outbox WHERE id = ?", (item_id,)).fetchone()[0]
        assert pending_count == 1

        # Second delivery succeeds -> row MUST be dropped from SQLite (0 residual rows with user_text/reply_text).
        delivered_items: list[Any] = []

        async def _accept(item: Any) -> bool:
            delivered_items.append(item)
            return True

        # Reset next_attempt_at so the retry is due immediately.
        with closing(sqlite3.connect(host.ledger.path)) as conn:
            conn.execute("UPDATE outbox SET next_attempt_at = 0 WHERE id = ?", (item_id,))
            conn.commit()
        sender._send = _accept
        assert await sender.flush() == 1
        assert len(delivered_items) == 1
        with closing(sqlite3.connect(host.ledger.path)) as conn:
            remaining = conn.execute("SELECT COUNT(*) FROM outbox WHERE id = ?", (item_id,)).fetchone()[0]
        assert remaining == 0
    finally:
        await sender.close()


def _count_outbox_rows(db_path: Any, item_id: int) -> int:
    from contextlib import closing
    import sqlite3

    with closing(sqlite3.connect(db_path)) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM outbox WHERE id = ?", (item_id,)).fetchone()[0])


async def test_r15_2_outbox_sender_prunes_expired_startup_rows_and_drops_unretryable_ttl_failures(
    server, hosts, tmp_path
):
    from contextlib import closing
    import sqlite3
    import time

    from nekopower.host.outbox import OutboxSender

    now = [time.time()]
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())

    # 1. Startup prune: expired row with next_attempt_at far in the FUTURE is dropped before flushing.
    expired_id = await host.reporter.self_settings_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="STALE_FUTURE_RETRY_USER",
        reply_text="STALE_FUTURE_RETRY_REPLY",
        lang="zh",
        event_id="ev-r15-expired-future",
        created_at=now[0] - 120.0,
    )
    fresh_id = await host.reporter.self_settings_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="FRESH_USER",
        reply_text="FRESH_REPLY",
        lang="zh",
        event_id="ev-r15-fresh",
        created_at=now[0] - 5.0,
    )
    assert host.ledger.path is not None
    now[0] = time.time() + 1.0
    with closing(sqlite3.connect(host.ledger.path)) as conn:
        conn.execute("UPDATE outbox SET next_attempt_at = ? WHERE id = ?", (now[0] + 600.0, expired_id))
        conn.commit()

    delivered_ids: list[str] = []
    fresh_done = asyncio.Event()

    async def _send_ok(item: Any) -> bool:
        delivered_ids.append(item.payload["event_id"])
        if item.payload["event_id"] == "ev-r15-fresh":
            fresh_done.set()
        return True

    sender = OutboxSender(host.ledger, clock=lambda: now[0])
    try:
        sender.attach(_send_ok)
        await asyncio.wait_for(fresh_done.wait(), timeout=5.0)
        await wait_until(
            lambda: _count_outbox_rows(host.ledger.path, expired_id) == 0
            and _count_outbox_rows(host.ledger.path, fresh_id) == 0,
            timeout=5.0,
            what="startup prune dropping expired future-scheduled row and fresh row dropping after delivery",
        )
        assert delivered_ids == ["ev-r15-fresh"]
    finally:
        await sender.close()

    # 2. Failed delivery whose next retry exceeds TTL is dropped immediately instead of kept in SQLite.
    fixed_now = now[0]
    near_ttl_id = await host.reporter.self_settings_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="打开字幕",
        user_text="NEAR_TTL_USER",
        reply_text="NEAR_TTL_REPLY",
        lang="zh",
        event_id="ev-r15-near-ttl",
        created_at=fixed_now - 59.5,
    )
    with closing(sqlite3.connect(host.ledger.path)) as conn:
        conn.execute("UPDATE outbox SET next_attempt_at = 0 WHERE id = ?", (near_ttl_id,))
        conn.commit()
    attempted: list[int] = []

    async def _fail_send(item: Any) -> bool:
        attempted.append(item.id)
        return False

    sender2 = OutboxSender(host.ledger, clock=lambda: fixed_now)
    try:
        sender2._send = _fail_send
        assert await sender2.flush() == 0
        assert attempted == [near_ttl_id]
        assert _count_outbox_rows(host.ledger.path, near_ttl_id) == 0
    finally:
        await sender2.close()
