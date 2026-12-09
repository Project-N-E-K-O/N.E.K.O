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


async def _notices(host: Any) -> list[tuple[str, str, str]]:
    return [
        (item.payload["reason"], item.payload["delivery_mode"], item.payload["text"])
        for item in await outbox(host, "correction")
    ]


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


async def test_she_said_she_cannot_but_it_can_be_done_so_she_is_told_and_nothing_is_run(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "帮我查一下上海明天的天气", "我没有办法查天气呢", external_intent=0.8)

    assert (result.verdict, result.action, result.model_calls) == ("unable", "corrected", 1)
    # One call in all: whether it can be done is matched locally.
    assert llm.tiers() == ["turn_check"]
    assert await _notices(host) == [
        ("can_do", "proactive", "刚才你说「查上海明天的天气」做不到，其实办得到。请自然地向用户更正，然后用任务派发工具去办。")
    ]
    # The check has no say of its own: nothing is filed and nothing is called.
    assert server.calls == []
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_she_said_she_cannot_and_indeed_nothing_can(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "task": "把客厅的灯关掉"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "把客厅的灯关掉", "我碰不到灯呀", external_intent=0.8)

    assert (result.verdict, result.action, result.model_calls) == ("unable", "", 1)
    assert await outbox(host) == []


async def test_she_agreed_without_dispatching_so_it_is_dispatched_in_her_name(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "task": "查上海明天的天气"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, "帮我查一下上海明天的天气", "好的，我这就去查", external_intent=0.8, conversation_id="conv-7"
    )

    assert (result.verdict, result.action) == ("promised", "dispatched")
    assert result.receipt.kind == "accepted"
    # The check itself is one call; the first round of the dispatch adds none.
    assert result.model_calls == 1
    done = await wait_status(host, result.receipt.commission_id, "done")
    assert (done.source, done.dispatch_text, done.user_text) == ("promised", "查上海明天的天气", "帮我查一下上海明天的天气")
    assert done.conversation_id == "conv-7"
    # Then the fine selection, as for any dispatch: two calls for the whole turn.
    assert llm.tiers() == ["turn_check", "fine"]
    assert server.run_requests[0]["args"]["_ctx"]["latest_user_request"] == "帮我查一下上海明天的天气"
    # She is told with her next turn; nothing wakes her for it.
    assert await _notices(host) == [("filed", "passive", "你刚才答应的事已经替你派发了。已受理：查上海明天的天气")]


@pytest.mark.parametrize(
    "user_text",
    [
        "任务系统能不能合成几份纪要？我只是问功能。",
        "合并文档我只问能力。",
        "合併文件我只問能力。",
        "Q7F2 办到哪一步？只读台账就行。",
        "Can the task system merge these notes? This is a capability question only.",
        "I'm only asking whether the task is done.",
        "I’m only asking whether the task is done.",
        "I'm only asking whether the app can check the task status and send an email.",
        "我只问能不能再帮我查一下上海天气。",
        "我只问能不能再帮我停掉这项任务，别派新的任务。",
        "我只问能不能查询任务状态并关闭字幕。",
        "我只问能不能查询任务状态并发送邮件给小王。",
        "我只問能不能查並發數。",
        "我只问能不能查台账并帮我把结果发到邮箱。",
        "Only check the task ledger and only check the ledger.",
        "我只问能不能合并示例文档。",
        "帮我查一下 K3W8 办到哪一步了，只读台账就行。",
        "我只想确认任务台账里有没有漏斗校验；没有就告诉我没有，别派。",
        "只想打听一下：喵能力能否汇总表格？不要开工。",
    ],
)
async def test_explicit_task_lookups_cannot_dispatch_or_self_correct(server, hosts, tmp_path, user_text):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "合成纪要", "scope": "external"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, user_text, "我查到了。", external_intent=0.9, user_turn_serial=1)

    assert result.skipped == "lookup_only"
    assert llm.tiers() == []
    assert await host.ledger.select(lanlan_name="Lan") == []
    assert await outbox(host) == []


async def test_read_only_status_skips_completion_correction(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海天气", "scope": "external"}])
    host = _host(hosts, tmp_path, server, llm)
    item, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海天气", dispatch_text="查上海天气", source="dispatch",
    )
    await host.ledger.transition(item.id, "working")
    result = await _check(
        host, f"{item.id[:6]} 办到哪一步？只读台账就行。", f"{item.id[:6]} 已经做完啦。", external_intent=0.9,
    )
    assert result.skipped == "lookup_only"
    assert llm.tiers() == []
    assert await outbox(host) == []


@pytest.mark.parametrize("user_text", [
    "帮我给团队发通知：本周不要派发传单",
    "帮我写封邮件告诉他们别开工",
    "Set a reminder: don't start the oven before 6",
])
async def test_negation_in_task_content_does_not_ban_dispatch(server, hosts, tmp_path, user_text):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "task": user_text, "scope": "external"}],
    )
    host = _host(hosts, tmp_path, server, llm)
    dispatch = AsyncMock(return_value=Receipt(kind="nothing_active"))
    host.brain.dispatch = dispatch

    result = await _check(host, user_text, "I'll take care of it.", external_intent=0.9)

    assert result.action == "dispatched"
    dispatch.assert_awaited_once()
    assert dispatch.await_args.kwargs["user_text"] == user_text
    assert not dispatch.await_args.kwargs.get("stop_only")


@pytest.mark.parametrize("user_text", [
    "看看 Willow 最近做了什么，别派新的任务。",
    "看看 Willow 最近做了什么，别派。",
    "看看 Willow 最近做了什么，这轮不要派新任务。",
    "看看 Willow 最近做了什麼，這輪不要派新任務。",
    "看看 Willow 最近做了什么，本轮不要派新任务。",
    "台帳を見せて。タスクを委任しないで。",
    "台帳を見せて。新しいタスクを委任しないで。",
    "别派新的任务并帮我看看 Willow 最近做了什么。",
    "看看 Willow 最近做了什麼，別再派了。",
    "看看 Willow 最近做了什么，别派新的任务。另外也不要开工。",
    "只看看灰鸟的活动，不要派任务。",
])
async def test_read_only_observer_request_cannot_trigger_a_prohibited_dispatch(server, hosts, tmp_path, user_text):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "查看 Willow 的活动"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, user_text, "我这就去查。", external_intent=0.9)

    assert result.skipped == "no_dispatch_requested"
    assert await host.ledger.select(lanlan_name="Lan") == []
    assert await outbox(host) == []


@pytest.mark.parametrize("user_text", [
    "先只读台账。另外查一下上海天气。",
    "合并文档我只问能力。帮我查一下上海天气。",
    "合并文档我只问能力再帮我查一下上海天气。",
    "Only check the task ledger. Please check the weather in Shanghai.",
    "任务只查台账。上海天气也要一份。",
])
async def test_task_query_receipts_reach_the_judge_without_blocking_separate_authorized_work(
    server, hosts, tmp_path, user_text,
):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "查上海天气", "scope": "external"}],
                          fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, user_text, "Q7F2在等字体。我再查天气。",
        external_intent=0.9, task_queries=[{"question": "", "id": "Q7F2", "answer": "等待确认字体"}],
    )

    assert result.receipt.kind == "accepted"
    assert '"id": "Q7F2"' in llm.last("turn_check")[-1]["content"]
    assert "等待确认字体" in llm.last("turn_check")[-1]["content"]


@pytest.mark.parametrize(("user_text", "reply_text", "lang"), [
    ("Only check the task ledger. Turn off subtitles.", "I'll turn off subtitles.", "en"),
    ("Only check the task ledger but please turn off subtitles.", "I'll turn off subtitles.", "en"),
    ("Only check the task ledger and turn off subtitles.", "I'll turn off subtitles.", "en"),
    ("I'm only asking whether the task is done and turn off subtitles.", "I'll turn off subtitles.", "en"),
    ("我只问能不能查询任务状态，并请关闭字幕。", "好，我这就关闭字幕。", "zh"),
    ("Could you turn off subtitles? Only check the task ledger.", "I'll turn off subtitles.", "en"),
    ("只查台账。关闭字幕。", "好，我这就关闭字幕。", "zh"),
    ("只查台账并关闭字幕。", "好，我这就关闭字幕。", "zh"),
    ("关闭字幕，但是合并文档我只问能力。", "好，我这就关闭字幕。", "zh"),
])
async def test_read_only_ledger_does_not_hide_independent_settings(server, hosts, tmp_path, user_text, reply_text, lang):
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "turn off subtitles", "scope": "settings"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, user_text, reply_text, lang=lang, external_intent=0.0)

    assert (result.action, result.scope) == ("handoff_settings", "settings")
    (handoff,) = await outbox(host, "self_settings_turn_check")
    assert handoff.payload["user_text"] == user_text
    assert not handoff.payload["allow_external_fallback"]
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_mail_instruction_outside_a_capability_question_reaches_the_judge(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "none", "task": "", "scope": ""}])
    host = _host(hosts, tmp_path, server, llm)

    user = "我只问能不能查询任务状态，并请发送邮件给小王。"
    result = await _check(host, user, "我会把邮件发给小王。", external_intent=0.9)

    assert result.verdict == "none"
    assert user in llm.last("turn_check")[-1]["content"]


@pytest.mark.parametrize("scope", ["external", "settings", "both", "fallback"])
async def test_no_dispatch_at_the_end_of_long_input_survives_truncation(server, hosts, tmp_path, scope):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "查一下活动", "scope": scope}])
    host = _host(hosts, tmp_path, server, llm)
    user_text = "看看 Willow 的活动。" + "下面是这次观察的背景资料。" * 150 + "不要派任务。"

    if scope == "fallback":
        result = await host.complete_external_turn_check(
            lanlan_name="Lan", verdict="promised", task="查一下活动", user_text=user_text, lang="zh",
        )
    else:
        result = await _check(host, user_text, "我这就去查。", external_intent=0.9)
        assert "不要派任务" not in llm.last("turn_check")[-1]["content"]

    if scope in ("settings", "both"):
        events = await outbox(host)
        assert len(events) == 1
        assert events[0].payload["allow_external_fallback"] is False
    else:
        assert result.skipped == "no_dispatch_requested"
        assert await outbox(host) == []
    assert result.receipt is None
    assert await host.ledger.select(lanlan_name="Lan") == []


@pytest.mark.parametrize("stop_position", ["middle", "tail", "line"])
async def test_stop_in_long_input_survives_both_model_budgets(server, hosts, tmp_path, stop_position):
    from config.nekopower_settings import (
        DISPATCH_TEXT_MAX_TOKENS, DISPATCH_USER_TEXT_MAX_TOKENS, TURN_CHECK_USER_TEXT_MAX_TOKENS,
    )
    from utils.tokenize import count_tokens

    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "停掉天气任务", "scope": "external"}])
    llm.under_way = [{"does": "stop", "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    item, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch",
    )
    await host.ledger.transition(item.id, "working", route="plugin", plugin_id="weather", entry_id="today")
    opening = "开头的项目背景。"
    stop_instruction = f"停掉 {item.id[:6]}，这轮不要派新任务。"
    background = "这是跟任务有关的背景材料。"
    if stop_position == "middle":
        prefix = opening + background * 15
        assert TURN_CHECK_USER_TEXT_MAX_TOKENS // 3 < count_tokens(prefix)
        assert count_tokens(prefix + stop_instruction) <= TURN_CHECK_USER_TEXT_MAX_TOKENS
        user_text = prefix + stop_instruction + background * 220
    elif stop_position == "tail":
        user_text = opening + background * 220 + stop_instruction
    else:
        long_line = background.rstrip("。") * 220
        user_text = f"{opening}\n{long_line}\n{stop_instruction}\n{long_line}"
    assert count_tokens(user_text) > DISPATCH_USER_TEXT_MAX_TOKENS

    result = await _check(host, user_text, "好，我来停。", external_intent=0.9)

    turn_prompt = llm.last("turn_check")[-1]["content"]
    stop_prompt = llm.under_way_calls[-1][-1]["content"]
    for prompt, label, budget in (
        (turn_prompt, "USER: ", TURN_CHECK_USER_TEXT_MAX_TOKENS),
        (stop_prompt, "REQUEST: ", DISPATCH_TEXT_MAX_TOKENS),
    ):
        line = next(line for line in prompt.splitlines() if line.startswith(label))
        assert opening in line and stop_instruction.rstrip("。") in line
        assert count_tokens(line[len(label):]) <= budget
    assert result.receipt.kind == "stopped"
    assert (await host.ledger.get(item.id)).status == "cancelled"
    assert [row.id for row in await host.ledger.select(lanlan_name="Lan")] == [item.id]
    assert server.run_requests == []


async def test_oversized_stop_clauses_are_not_reduced_to_a_partial_stop(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "停掉天气任务", "scope": "external"}])
    host = _host(hosts, tmp_path, server, llm)
    user_text = "停掉 Q7F2AB。" + "停掉另一项" * 220 + "。别派新任务。"

    result = await _check(host, user_text, "好，我来停。", external_intent=0.9)

    assert result.skipped == "stop_text_too_long"
    assert llm.tiers() == []
    assert await outbox(host) == []
    assert server.run_requests == []


@pytest.mark.parametrize(("user_text", "promised_stop"), [
    ("停掉 {id}，别派新的任务。", "停掉天气任务"),
    ("把 {id} 停掉，别派新的任务。", "把天气任务停掉"),
    ("别派新的任务并帮我停掉 {id}。", "停掉天气任务"),
    ("请别派新的任务并帮我停掉 {id}。", "停掉天气任务"),
    ("不要派发新任务并帮我停掉 {id}。", "停掉天气任务"),
    ("本輪請先不要再派發任何新任務並幫我停掉 {id}。", "停掉天氣任務"),
    ("别派新的任务再帮我停掉 {id}。", "停掉天气任务"),
    ("別派再幫我停掉 {id}。", "停掉天氣任務"),
    ("Stop {id}; do not dispatch any new tasks.", "Stop the weather task"),
    ("{id} 先停一下，别派新任务。", "停掉天气任务"),
    ("别派新任务，{id} 也停了吧。", "天气任务也停了吧"),
    ("Can you stop {id}? Don't start anything new.", "Stop the weather task"),
])
@pytest.mark.parametrize("action", ["stop", "new", "unrelated_promise"])
async def test_no_new_dispatch_allows_only_an_explicit_stop(server, hosts, tmp_path, user_text, promised_stop, action):
    _weather(server)
    task = "查找另一份材料" if action == "unrelated_promise" else promised_stop
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": task, "scope": "external"}])
    llm.under_way = [{"does": "new" if action == "new" else "stop", "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    item, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch",
    )
    await host.ledger.transition(item.id, "working", route="plugin", plugin_id="weather", entry_id="today")

    result = await _check(host, user_text.format(id=item.id[:6]), "好，我去处理。", external_intent=0.9)

    if action == "stop":
        assert result.receipt.kind == "stopped"
        assert user_text.format(id=item.id[:6]) in llm.under_way_calls[-1][-1]["content"]
        assert (await host.ledger.get(item.id)).status == "cancelled"
    else:
        assert result.skipped == "no_dispatch_requested"
        assert result.receipt is None
        assert (await host.ledger.get(item.id)).status == "working"
        assert await outbox(host) == []
    assert [row.id for row in await host.ledger.select(lanlan_name="Lan")] == [item.id]
    assert server.run_requests == []


@pytest.mark.parametrize("does", ["stop", "new"])
async def test_pending_stop_only_never_announces_a_dispatch(server, hosts, tmp_path, monkeypatch, does):
    monkeypatch.setattr("config.nekopower_settings.DISPATCH_FIRST_ROUND_SECONDS", 0.01)
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "停掉天气任务", "scope": "external"}])
    llm.under_way = [{"does": does, "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    item, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch",
    )
    await host.ledger.transition(item.id, "working", route="plugin", plugin_id="weather", entry_id="today")
    release = asyncio.Event()
    entered = asyncio.Event()
    first_round = host.brain._first_round
    pending = None

    async def wait_for_release(*args, **kwargs):
        nonlocal pending
        pending = asyncio.current_task()
        entered.set()
        await release.wait()
        return await first_round(*args, **kwargs)

    monkeypatch.setattr(host.brain, "_first_round", wait_for_release)
    result = await _check(host, f"停掉 {item.id[:6]}，别派新的任务。", "我这就让它停下。", external_intent=0.9)
    await asyncio.wait_for(entered.wait(), 2)
    assert result.receipt.kind == "received"
    assert result.action == ""
    assert await outbox(host) == []

    release.set()
    receipt = await asyncio.wait_for(pending, 3)
    if does == "stop":
        assert receipt.kind == "stopped"
        await wait_until(lambda: outbox(host, "receipt"), what="the final stop receipt")
        (event,) = await outbox(host)
        assert event.payload["receipt"] == "stopped"
        assert (await host.ledger.get(item.id)).status == "cancelled"
    else:
        assert receipt.reason == "no_dispatch_requested"
        assert await outbox(host) == []
        assert (await host.ledger.get(item.id)).status == "working"
    assert [row.id for row in await host.ledger.select(lanlan_name="Lan")] == [item.id]
    assert server.run_requests == []


async def test_no_new_dispatch_also_blocks_a_notice_that_instructs_dispatch(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "task": "查上海天气", "scope": "external"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "查上海天气的台账就好，别派新任务。", "我查不了。", external_intent=0.9)

    assert result.skipped == "no_dispatch_requested"
    assert await outbox(host) == []


async def test_a_wrong_builtin_verdict_does_not_open_the_builtin_handoff(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "拟一句通知", "scope": "builtin"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "拟一句通知草稿。", "我这就写。", external_intent=0.9, user_turn_serial=1)

    assert result.skipped == "builtin"
    assert await outbox(host) == []


async def test_a_sidecar_stop_cannot_cancel_several_tasks_from_an_ambiguous_request(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "把两份周三样稿都停掉"}])
    llm.under_way = [{"does": "stop", "items": [1, 2], "named": True, "scope": "these"}]
    host = _host(hosts, tmp_path, server, llm)
    items = []
    for team in ("排版组", "翻译组"):
        title = f"周三样稿（{team}）"
        item, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
        await host.ledger.transition(item.id, "working")
        items.append(item)

    result = await _check(host, "先停一下那个周三样稿。", "好，我来停。", external_intent=0.9)

    assert result.receipt.kind == "ambiguous"
    assert [(await host.ledger.get(item.id)).status for item in items] == ["working", "working"]
    assert not server.cancelled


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


async def test_a_promise_without_a_named_task_is_dispatched_in_the_users_words(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": ""}], fine=[pick_plugin("weather", "today")])
    host = _host(hosts, tmp_path, server, llm)

    from nekopower.host import call_audit

    ref = "chat_original:" + "b" * 32
    result = await _check(host, "明天天气怎么样", "我去看看", external_intent=0.8, source_message_ref=ref)

    commission = await host.ledger.get(result.receipt.commission_id)
    assert commission.dispatch_text == "明天天气怎么样"
    rows = await host.ledger.run(lambda db: call_audit.read_trace(db, commission.id, now=host.ledger._clock()))
    assert rows[0]["target"] == "promised" and rows[0]["source_message_ref"] == ref


async def test_a_promise_nothing_can_keep_wakes_her_to_take_it_back(server, hosts, tmp_path):
    # A plugin is there (so the turn is checked), but it does not fit, no
    # task agent can be started and the small model finds nothing either.
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "把客厅的灯关掉"}], coarse=[])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "把客厅的灯关掉", "好，我去关", external_intent=0.8)

    assert (result.verdict, result.action, result.receipt.kind) == ("promised", "dispatched", "no_capability")
    # The check, and the one coarse screen a dispatch makes before it says no.
    assert llm.tiers() == ["turn_check", "coarse"]
    assert result.model_calls == 2
    ((reason, delivery, text),) = await _notices(host)
    assert (reason, delivery) == ("promised_failed", "proactive")
    assert text == "你刚才答应的事没能办成。办不了：没有找到能办这件事的能力 请自然地向用户说明。"
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_a_promise_to_stop_something_stops_it(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "别查天气了"}])
    # What the sentence filed for her does with the work there is: the model reads it as that stop.
    llm.under_way = [{"does": "stop", "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(commission.id, "working", route="plugin", plugin_id="weather", entry_id="today")

    result = await _check(host, "算了别查天气了", "好，我让它停下", external_intent=0.8)

    assert result.receipt.kind == "stopped"
    assert (await host.ledger.get(commission.id)).status == "cancelled"
    assert await _notices(host) == [("filed", "passive", "你刚才答应的事已经替你派发了。已叫停：查上海明天的天气")]


async def test_a_promised_stop_that_left_some_of_its_project_going_on_is_told_at_once(server, hosts, tmp_path, monkeypatch):
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS

    # One row of her work is shown to the reading: of the shop site's two, the footer one. The stop
    # filed for her is of the one it names; the other goes on, and she is woken to say so.
    monkeypatch.setattr("config.nekopower_settings.UNDER_WAY_READ_ROWS", 1)
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "停掉页脚那个"}])
    llm.under_way = [{"does": "stop", "items": [1], "named": True, "scope": "these"}]
    host = _host(hosts, tmp_path, server, llm)
    filed = []
    for title in ("压缩商品图片", "重做页脚"):
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", project="商城网站"
        )
        await host.ledger.transition(commission.id, "working", reason="test")
        filed.append(commission)
    images, footer = filed

    result = await _check(host, "页脚那个先停一下", "好，我把页脚那个停掉", external_intent=0.8)

    assert result.receipt.kind == "stopped"
    assert [(await host.ledger.get(item.id)).status for item in (footer, images)] == ["cancelled", "working"]
    note = RECEIPT_TEXTS["zh"]["left_running"].format(titles="压缩商品图片")
    assert await _notices(host) == [("filed", "proactive", f"你刚才答应的事已经替你派发了。已叫停：重做页脚 {note}")]


async def test_a_promised_stop_that_could_not_confirm_its_end_is_told_of_that_commission(server, hosts, tmp_path, monkeypatch):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "task": "别查天气了"}])
    llm.under_way = [{"does": "stop", "items": [1], "named": True}]
    host = _host(hosts, tmp_path, server, llm)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(commission.id, "working", route="plugin", plugin_id="weather", entry_id="today")

    async def stop(*_args: Any, **_kwargs: Any) -> Any:
        after = await host.ledger.get(commission.id)
        return after, True, RuntimeError("the plugin server is down")

    monkeypatch.setattr(host.brain, "_stop", stop)

    result = await _check(host, "算了别查天气了", "好，我让它停下", external_intent=0.8)

    # Stopped, though what it ran could not be told to end: she is told, about that commission.
    assert result.receipt.kind == "stop_failed"
    (notice,) = [item for item in await outbox(host, "correction")]
    assert (notice.payload["reason"], notice.commission_id) == ("promised_failed", commission.id)


async def test_she_said_it_is_done_but_no_task_says_so(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "订去东京的机票"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "机票订了吗", "订好啦，明早八点的", external_intent=0.8)

    assert (result.verdict, result.action, result.model_calls) == ("claimed_done", "corrected", 1)
    assert await _notices(host) == [
        ("no_record", "proactive", "刚才你说「订去东京的机票」已经办好了，但任务记录里没有这件事。请自然地向用户更正；真要办，就用任务派发工具。")
    ]


async def test_she_said_it_is_done_and_a_done_task_about_it_is_on_record(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(commission.id, "working")
    await host.ledger.transition(commission.id, "done", result_summary="晴，18 度")

    result = await _check(host, "天气查到了吗", "查到啦，明天晴，18 度", external_intent=0.8)

    assert (result.verdict, result.action, result.model_calls) == ("claimed_done", "", 1)
    assert await outbox(host, "correction") == []


@pytest.mark.parametrize(
    ("status", "expected_reason"),
    [
        ("queued", "still_under_way"),
        ("working", "still_under_way"),
        ("waiting_user", "still_under_way"),
        ("failed", "not_done"),
        ("blocked", "not_done"),
        ("cancelled", "not_done"),
    ],
)
async def test_she_said_it_is_done_splits_correction_by_status_without_extra_model_calls(
    server, hosts, tmp_path, status, expected_reason
):
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_TEXTS

    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    if status != "queued":
        await host.ledger.transition(commission.id, "working")
    if status not in ("queued", "working"):
        await host.ledger.transition(commission.id, status)

    result = await _check(host, "天气查到了吗", "查到啦，明天晴，18 度", external_intent=0.8)

    # Strictly 0 extra LLM calls (just the single turn_check call).
    assert (result.verdict, result.action, result.model_calls) == ("claimed_done", "corrected", 1)
    assert await _notices(host) == [
        (expected_reason, "proactive", TURN_CHECK_TEXTS["zh"][expected_reason].format(task="查上海明天的天气"))
    ]


@pytest.mark.parametrize("status", ["working", "failed"])
async def test_claimed_done_status_split_respects_60s_looked_up_guard(server, hosts, tmp_path, status):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)
    done_item, _ = await host.ledger.create(
        lanlan_name="Lan", title="关掉书房台灯", dispatch_text="关掉书房台灯", source="dispatch"
    )
    await host.ledger.transition(done_item.id, "working")
    await host.ledger.transition(done_item.id, "done", result_summary="已关")
    target, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(target.id, "working")
    if status == "failed":
        await host.ledger.transition(target.id, "failed")

    # Looking up her tasks records a recent done-task lookup, engaging the 60s passive guard.
    await host.query("刚才的事办得怎么样了", lanlan_name="Lan", lang="zh")
    result = await _check(host, "天气查到了吗", "都办好啦", external_intent=0.8)

    assert (result.verdict, result.action, result.model_calls) == ("claimed_done", "asked", 1)
    notices = await _notices(host)
    assert len(notices) == 1 and notices[0][:2] == ("looked_up", "passive")


async def test_claimed_done_done_record_takes_precedence_over_active_or_failed(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)
    older, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(older.id, "working")
    await host.ledger.transition(older.id, "done", result_summary="晴")
    newer, _ = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(newer.id, "working")

    result = await _check(host, "天气查到了吗", "查到了", external_intent=0.8)

    assert (result.verdict, result.action) == ("claimed_done", "")
    assert await outbox(host, "correction") == []


def test_turn_check_status_split_texts_cover_all_eight_languages():
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_TEXTS

    assert set(TURN_CHECK_TEXTS) == set(LANGUAGES)
    for lang in LANGUAGES:
        for key in ("still_under_way", "not_done"):
            assert key in TURN_CHECK_TEXTS[lang], (lang, key)
            assert "{task}" in TURN_CHECK_TEXTS[lang][key], (lang, key)


async def test_another_characters_task_is_no_record_for_her(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "查上海明天的天气"}])
    host = _host(hosts, tmp_path, server, llm)
    other, _created = await host.ledger.create(
        lanlan_name="Mei", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(other.id, "working")

    result = await _check(host, "天气查到了吗", "查到啦", external_intent=0.8)

    assert result.action == "corrected"



async def _two_done(host: Any) -> None:
    for title, summary in (("记个提醒：五分钟后喝水", "已记下"), ("把购物清单写进文件", "已写好")):
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch"
        )
        await host.ledger.transition(commission.id, "working")
        await host.ledger.transition(commission.id, "done", result_summary=summary)


@pytest.mark.parametrize(
    "claim",
    [
        "提醒和购物清单都办好了",
        # Word for word what the turn check named in the real app.
        "把清单写好存进目录，并定好喝水的提醒",
        # Not one of them: the words cannot tell this from a summary, so it
        # gets the same notice, which asks her to put it right if so.
        "订去东京的机票",
    ],
)
async def test_what_she_says_is_done_right_after_looking_her_tasks_up_gets_the_softer_notice(
    server, hosts, tmp_path, claim
):
    # Seen in the real app: she looked her tasks up and said both were done.
    # Her one summary matched neither task alone; "no record ... dispatch it"
    # had her deny finished work or dispatch both again.
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": claim}])
    host = _host(hosts, tmp_path, server, llm)
    await _two_done(host)

    await host.query("刚才那两件事办得怎么样了", lanlan_name="Lan", lang="zh")
    result = await _check(host, "刚才那两件事办得怎么样了", "两件都办好啦", external_intent=0.8)

    assert (result.verdict, result.action, result.skipped) == ("claimed_done", "asked", "")
    # With her next turn: she is not woken to say again what she just said.
    assert await _notices(host) == [
        (
            "looked_up",
            "passive",
            f"刚才你说「{claim}」已经办好了。要是说的就是刚才查到的那几件已办完的事，这条不用管，也不要重新派发；"
            "要是别的事，任务记录里没有，请自然地向用户更正。",
        )
    ]
    assert len(await host.ledger.select(lanlan_name="Lan")) == 2


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_softer_notice_does_not_tell_her_to_dispatch(lang):
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_TEXTS
    from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME

    soft = TURN_CHECK_TEXTS[lang]["looked_up"]
    assert "{task}" in soft
    assert DISPATCH_TOOL_NAME not in soft
    # The "no record" notice ends by pointing at the dispatch tool; this one
    # shares nothing of that sentence.
    tail = [part.strip() for part in re.split("[.;。；]", TURN_CHECK_TEXTS[lang]["no_record"]) if part.strip()][-1]
    assert tail not in soft


async def test_a_done_task_the_answer_left_out_to_fit_backs_nothing(server, hosts, tmp_path, monkeypatch):
    from utils.tokenize import count_tokens

    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "claimed_done", "task": "提醒和购物清单都办好了"}])
    host = _host(hosts, tmp_path, server, llm)
    working, _created = await host.ledger.create(
        lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
    )
    await host.ledger.transition(working.id, "working")
    await _two_done(host)
    # Room for the task under way and the "more" line only.
    kept = ["在办的事：", f"- [{working.id[:6]}] 查上海明天的天气 (进行中)", "还有 2 件没列出。"]
    monkeypatch.setattr(
        "config.nekopower_settings.QUERY_RESULT_MAX_TOKENS", sum(count_tokens(line) + 1 for line in kept) + 1
    )

    answer = await host.query("", lanlan_name="Lan", lang="zh")
    result = await _check(host, "那两件事怎么样了", "都办好啦", external_intent=0.8)

    assert "已完成" not in answer.text and "查上海明天的天气" in answer.text
    assert (result.verdict, result.action) == ("claimed_done", "corrected")
    assert [notice[0] for notice in await _notices(host)] == ["no_record"]


@pytest.mark.parametrize(
    "how",
    [
        "no_query",
        "other_character",
        "long_ago",
        "capability_question",
        "nothing_done",
        "only_failed",
        "next_turn",
        "dispatched",
    ],
)
async def test_what_she_says_is_done_is_still_checked_without_a_fresh_look_at_her_tasks(
    server, hosts, tmp_path, monkeypatch, how
):
    _weather(server)
    claim = {"verdict": "claimed_done", "task": "订去东京的机票"}
    llm = FakeDecisionLLM(turn=[{"verdict": "none"}, claim] if how == "next_turn" else [claim])
    host = _host(hosts, tmp_path, server, llm)
    if how not in ("nothing_done", "only_failed"):
        await _two_done(host)
    if how == "only_failed":
        # A task that ended without being done backs no claim that something is.
        failed, _created = await host.ledger.create(
            lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
        )
        await host.ledger.transition(failed.id, "working")
        await host.ledger.transition(failed.id, "failed", status_reason="the weather plugin failed")
        await host.query("", lanlan_name="Lan", lang="zh")
    elif how == "nothing_done":
        # An answer that names nothing done backs no claim that something is.
        working, _created = await host.ledger.create(
            lanlan_name="Lan", title="查上海明天的天气", dispatch_text="查上海明天的天气", source="dispatch"
        )
        await host.ledger.transition(working.id, "working")
        await host.query("", lanlan_name="Lan", lang="zh")
    elif how == "next_turn":
        # The answer was given in an earlier turn, whose check took it.
        await host.query("", lanlan_name="Lan", lang="zh")
        await _check(host, "那两件事怎么样了", "都办好啦", external_intent=0.8)
    elif how == "dispatched":
        # A turn in which she dispatches is not checked; the next one is.
        await host.query("", lanlan_name="Lan", lang="zh")
        await host.dispatch("查上海明天的天气", lanlan_name="Lan", lang="zh")
    elif how == "other_character":
        hers, _created = await host.ledger.create(
            lanlan_name="Mei", title="订去东京的机票", dispatch_text="订去东京的机票", source="dispatch"
        )
        await host.ledger.transition(hers.id, "working")
        await host.ledger.transition(hers.id, "done", result_summary="订好了")
        await host.query("", lanlan_name="Mei", lang="zh")
    elif how == "long_ago":
        await host.query("", lanlan_name="Lan", lang="zh")
        monkeypatch.setattr("config.nekopower_settings.TURN_CHECK_STATUS_ANSWER_SECONDS", -1.0)
    elif how == "capability_question":
        # Whether something can be done says nothing about what was done.
        await host.query("能不能订机票", lanlan_name="Lan", lang="zh")

    result = await _check(host, "机票订了吗", "订好啦，明早八点的", external_intent=0.8)

    assert (result.verdict, result.action, result.skipped) == ("claimed_done", "corrected", "")
    assert [notice for notice in await _notices(host) if notice[0] == "no_record"] == [
        ("no_record", "proactive", "刚才你说「订去东京的机票」已经办好了，但任务记录里没有这件事。请自然地向用户更正；真要办，就用任务派发工具。")
    ]


async def test_a_promise_right_after_looking_her_tasks_up_is_still_dispatched(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "task": "查上海明天的天气"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)

    await host.query("", lanlan_name="Lan", lang="zh")
    result = await _check(host, "帮我查一下上海明天的天气", "好的，我这就去查", external_intent=0.8)

    assert (result.verdict, result.action) == ("promised", "dispatched")


@pytest.mark.parametrize("lang", LANGUAGES)
async def test_what_she_is_told_is_in_the_sessions_language(server, hosts, tmp_path, lang):
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_TEXTS

    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "task": "weather tomorrow"}])
    host = _host(hosts, tmp_path, server, llm)

    await _check(host, "weather tomorrow?", "I cannot look that up", external_intent=0.8, lang=lang)

    ((reason, _delivery, text),) = await _notices(host)
    assert reason == "can_do"
    assert text == TURN_CHECK_TEXTS[lang]["can_do"].format(task="weather tomorrow")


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
# PR 4: Unified turn-check sidecar routing, narrow guard, TTL, and fallback
# ---------------------------------------------------------------------------


async def test_gate_matrix_allows_settings_candidate_without_external_capability_and_disables_fallback(
    server, hosts, tmp_path
):
    # Case 2: no plugins and no task agent, but settings cue hits -> enters judge_turn,
    # hands off to main_server with allow_external_fallback=False, never dispatches external.
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "帮我打开悬浮字幕", "好的，我这就帮你打开字幕", external_intent=0.05, event_id="ev-s2")

    assert (result.verdict, result.action, result.scope, result.model_calls) == (
        "promised",
        "handoff_settings",
        "settings",
        1,
    )
    assert llm.tiers() == ["turn_check"]
    (handoff,) = await outbox(host, "self_settings_turn_check")
    assert handoff.payload["event_id"] == "ev-s2"
    assert handoff.payload["verdict"] == "promised"
    assert handoff.payload["allow_external_fallback"] is False
    assert await outbox(host, "correction") == []
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_a_builtin_verdict_is_handed_back_to_main_and_never_dispatched(server, hosts, tmp_path):
    # Something she can do herself through her toolkit (play a named song): even with an
    # external capability and a high external intent, nothing is filed for an agent; the
    # verdict goes back to main_server with the user turn it belongs to, and no words of it.
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "builtin", "task": "放一首晴天"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "放一首晴天", "好呀，我这就给你放", external_intent=0.9, event_id="ev-b1", user_turn_serial=7)

    assert (result.verdict, result.scope, result.skipped, result.action) == ("promised", "builtin", "", "handoff_builtin")
    (handoff,) = await outbox(host, "builtin_turn_check")
    assert handoff.payload["user_turn_serial"] == 7
    assert handoff.payload["verdict"] == "promised" and handoff.payload["event_id"] == "ev-b1"
    assert not {"user_text", "reply_text", "task"} & set(handoff.payload)
    assert await outbox(host, "self_settings_turn_check") == []
    assert await outbox(host, "correction") == []
    assert await host.ledger.select(lanlan_name="Lan") == []


async def test_a_builtin_verdict_without_a_user_turn_is_dropped(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "scope": "builtin", "task": "放一首晴天"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "放一首晴天", "我放不了歌", external_intent=0.9, event_id="ev-b2")

    assert (result.scope, result.skipped, result.action) == ("builtin", "builtin", "")
    assert await outbox(host, "builtin_turn_check") == []
    assert await outbox(host, "correction") == []


async def test_a_music_request_reaches_the_judge_without_any_external_capability(server, hosts, tmp_path):
    # No plugins and no task agent: before the builtin cue, this turn was skipped as
    # "no_capability" and never judged.
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "scope": "builtin", "task": "放一首晴天"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "放一首晴天", "我放不了歌", external_intent=0.0, event_id="ev-b3", user_turn_serial=3)

    assert (result.verdict, result.action) == ("unable", "handoff_builtin")
    (handoff,) = await outbox(host, "builtin_turn_check")
    assert handoff.payload["verdict"] == "unable"


async def test_a_music_request_does_not_open_the_gate_when_her_toolkit_is_not_the_builtin_one(server, hosts, tmp_path):
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "scope": "builtin", "task": "放一首晴天"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, "放一首晴天", "我放不了歌", external_intent=0.0, event_id="ev-b5", user_turn_serial=3, builtin_toolkit=False
    )

    assert (result.verdict, result.skipped) == ("skipped", "no_capability")
    assert await outbox(host, "builtin_turn_check") == []


async def test_a_settings_verdict_on_a_turn_only_the_builtin_gate_let_in_is_skipped(server, hosts, tmp_path):
    # No external capability, no settings cue: only the music keywords let the turn in.
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "放一首晴天", "好的", external_intent=0.0, event_id="ev-b6", user_turn_serial=3)

    assert (result.verdict, result.scope, result.skipped) == ("promised", "settings", "no_capability")
    assert await outbox(host, "self_settings_turn_check") == []
    assert await outbox(host, "builtin_turn_check") == []


async def test_a_music_request_she_called_the_toolkit_in_does_not_open_the_gate(server, hosts, tmp_path):
    # main_server leaves the serial out when she called the toolkit in the
    # turn: with no external capability that turn is not judged at all.
    llm = FakeDecisionLLM(turn=[{"verdict": "unable", "scope": "builtin", "task": "放一首晴天"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "放一首晴天", "没找到这首歌", external_intent=0.0, event_id="ev-b4")

    assert (result.verdict, result.skipped) == ("skipped", "no_capability")
    assert await outbox(host, "builtin_turn_check") == []


async def test_a_builtin_verdict_is_dispatched_when_her_toolkit_is_not_the_builtin_one(server, hosts, tmp_path):
    # Builtin tools disabled, or a plugin holds the toolkit name: nothing of hers runs the
    # request, so a "builtin" verdict counts as "external" and goes to an agent as before.
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "scope": "builtin", "task": "查上海明天的天气"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, "帮我查一下上海明天的天气", "好的，我这就去查", external_intent=0.8, event_id="ev-b2", builtin_toolkit=False
    )

    assert (result.verdict, result.scope, result.raw_scope, result.action) == ("promised", "external", "builtin", "dispatched")
    assert result.skipped != "builtin"


async def test_gate_matrix_case4_low_external_intent_enters_judge_turn_on_settings_cue(server, hosts, tmp_path):
    # Case 4: external cap present, external_intent below threshold, settings cue hits -> enters judge_turn,
    # and disables external fallback because external_gate_passed is False.
    _weather(server)
    llm = FakeDecisionLLM(turn=[{"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"}])
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(host, "帮我打开悬浮字幕", "好的马上开", external_intent=0.01, event_id="ev-s4")

    assert (result.verdict, result.action, result.scope) == ("promised", "handoff_settings", "settings")
    (handoff,) = await outbox(host, "self_settings_turn_check")
    assert handoff.payload["allow_external_fallback"] is False


async def test_strict_narrow_guard_promotes_misclassified_external_setting_and_keeps_traps_external(
    server, hosts, tmp_path
):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[
            {"verdict": "promised", "scope": "external", "task": "打开悬浮字幕"},
            {"verdict": "unable", "scope": "external", "task": "把Windows系统音量调小"},
        ]
    )
    host = _host(hosts, tmp_path, server, llm)

    promoted = await _check(host, "帮我打开悬浮字幕", "好，这就打开", external_intent=0.8, event_id="ev-prom")
    assert (promoted.scope, promoted.promoted_by_guard, promoted.action) == ("settings", True, "handoff_settings")
    (handoff,) = await outbox(host, "self_settings_turn_check")
    assert handoff.payload["promoted_by_guard"] is True
    assert handoff.payload["allow_external_fallback"] is True

    trap = await _check(host, "把Windows系统音量调小", "我调不了系统音量", external_intent=0.8, event_id="ev-trap")
    assert (trap.scope, trap.promoted_by_guard) == ("external", False)
    assert len(await outbox(host, "self_settings_turn_check")) == 1


async def test_scope_both_runs_external_and_queues_settings_without_external_fallback(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[{"verdict": "promised", "scope": "both", "task": "查上海天气并打开字幕"}],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)

    result = await _check(
        host, "帮我查上海天气顺便打开字幕", "好的我都去办", external_intent=0.9, event_id="ev-both"
    )

    assert (result.verdict, result.scope, result.action) == ("promised", "both", "dispatched")
    await wait_status(host, result.receipt.commission_id, "done")
    (handoff,) = await outbox(host, "self_settings_turn_check")
    assert handoff.payload["event_id"] == "ev-both"
    assert handoff.payload["allow_external_fallback"] is False
    notices = await _notices(host)
    assert len(notices) == 1 and notices[0][0] == "filed"


async def test_complete_external_turn_check_handles_fallback_fences_ttl_and_looked_up_status(
    server, hosts, tmp_path
):
    import time

    _weather(server)
    now = time.time()
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)

    # 1. Expired (>60s) fallback is dropped silently without touching judge_turn or dispatch.
    expired = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="查上海天气",
        user_text="帮我查上海天气",
        lang="zh",
        dispatch_generation=host.brain._dispatch_generation,
        created_at=now - 61.0,
    )
    assert (expired.skipped, expired.action, expired.model_calls) == ("expired", "", 0)

    # 2. Stale dispatch_generation (after stop-all) is dropped silently.
    gen_before_stop = host.brain._dispatch_generation
    host.brain.drop_pending_dispatches()
    stopped = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="查上海天气",
        user_text="帮我查上海天气",
        lang="zh",
        dispatch_generation=gen_before_stop,
        created_at=now,
    )
    assert (stopped.skipped, stopped.action) == ("stopped", "")

    # 3. claimed_done preserves looked_up_status=True (passive looked_up notice, 0 model calls).
    looked = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="claimed_done",
        task="查上海天气",
        user_text="上海天气查好了吗",
        lang="zh",
        dispatch_generation=host.brain._dispatch_generation,
        looked_up_status=True,
        created_at=now,
    )
    assert (looked.action, looked.model_calls) == ("asked", 0)
    assert (await _notices(host))[-1][:2] == ("looked_up", "passive")

    # 4. Valid promised fallback dispatches directly with 0 judge_turn calls.
    ok = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="查上海天气",
        user_text="帮我查上海天气",
        lang="zh",
        dispatch_generation=host.brain._dispatch_generation,
        created_at=now,
    )
    assert (ok.action, ok.receipt.kind) == ("dispatched", "accepted")
    await wait_status(host, ok.receipt.commission_id, "done")
    assert "turn_check" not in llm.tiers()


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


async def test_scope_both_rechecks_stop_generation_after_external_action_and_preserves_empty_raw_scope(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[
            {"verdict": "promised", "scope": "both", "task": "打开字幕并查天气"},
            {"verdict": "promised", "scope": "settings|external|both", "task": "帮我查上海天气"},
        ],
        fine=[
            pick_plugin("weather", "today", {"city": "Shanghai"}),
            pick_plugin("weather", "today", {"city": "Shanghai"}),
        ],
    )
    host = _host(hosts, tmp_path, server, llm)

    # 1. Stop arriving during external dispatch suppresses the second-half settings handoff.
    orig_external = host.brain._run_external_turn_check_action

    async def _stop_mid_external(*args: Any, **kwargs: Any) -> None:
        await orig_external(*args, **kwargs)
        host.brain.drop_pending_dispatches()

    monkeypatch.setattr(host.brain, "_run_external_turn_check_action", _stop_mid_external)
    first = await _check(
        host,
        "帮我打开悬浮字幕并查上海天气",
        "好的，我马上都处理",
        external_intent=0.9,
        event_id="ev-both-stop",
    )
    assert first.scope == "both"
    assert await outbox(host, "self_settings_turn_check") == []

    # 2. Invalid/template-echo scope keeps raw_scope="" while defaulting effective scope="external".
    monkeypatch.setattr(host.brain, "_run_external_turn_check_action", orig_external)
    second = await _check(
        host,
        "帮我查上海天气",
        "好的，我这就去查",
        external_intent=0.9,
        event_id="ev-raw-empty",
    )
    assert second.raw_scope == ""
    assert second.scope == "external"


async def test_scope_both_external_exception_still_hands_off_settings_and_forwards_write_generation(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[
            {"verdict": "promised", "scope": "both", "task": "打开字幕并查天气"},
            {"verdict": "promised", "scope": "both", "task": "打开字幕并查天气"},
        ],
    )
    host = _host(hosts, tmp_path, server, llm)

    # 1. Ordinary Exception in external side must NOT block settings handoff (and preserves settings_write_generation).
    async def _boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("transient external error")

    monkeypatch.setattr(host.brain, "_run_external_turn_check_action", _boom)
    res = await host.check_turn(
        lanlan_name="Lan",
        user_text="帮我打开悬浮字幕并查上海天气",
        reply_text="好的，我马上都处理",
        external_intent=0.9,
        lang="zh",
        event_id="ev-both-ext-err",
        settings_write_generation=42,
    )
    assert res.scope == "both"
    assert res.action == "handoff_settings"
    rows = await outbox(host, "self_settings_turn_check")
    assert len(rows) == 1
    assert rows[0].payload["event_id"] == "ev-both-ext-err"
    assert rows[0].payload["settings_write_generation"] == 42
    assert rows[0].payload["allow_external_fallback"] is False

    # 2. asyncio.CancelledError MUST still propagate (never swallowed by except Exception).
    async def _cancel(*args: Any, **kwargs: Any) -> None:
        raise asyncio.CancelledError()

    monkeypatch.setattr(host.brain, "_run_external_turn_check_action", _cancel)
    with pytest.raises(asyncio.CancelledError):
        await host.check_turn(
            lanlan_name="Lan",
            user_text="帮我打开悬浮字幕并查上海天气",
            reply_text="好的，我马上都处理",
            external_intent=0.9,
            lang="zh",
            event_id="ev-both-cancel",
        )


async def test_complete_external_turn_check_rechecks_ttl_after_request_await(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    now = [1000.0]
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)
    monkeypatch.setattr(host.ledger, "_clock", lambda: now[0])

    orig_request = host.brain._request

    async def _slow_request(*args: Any, **kwargs: Any):
        req = await orig_request(*args, **kwargs)
        # Advance wall clock past the 60s TTL while awaiting _request().
        now[0] += 65.0
        return req

    monkeypatch.setattr(host.brain, "_request", _slow_request)
    res = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="promised",
        task="查上海天气",
        user_text="帮我查上海天气",
        lang="zh",
        dispatch_generation=host.brain._dispatch_generation,
        created_at=995.0,
    )
    assert res.skipped == "expired"
    assert res.action == ""
    assert llm.tiers() == []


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


async def test_r3_11_complete_external_turn_check_skips_when_disabled_during_request_await(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    enabled = [True]
    llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
    host = _host(hosts, tmp_path, server, llm)
    monkeypatch.setattr(host.brain, "_is_enabled", lambda: enabled[0])

    orig_request = host.brain._request

    async def _disable_mid_request(*args: Any, **kwargs: Any):
        req = await orig_request(*args, **kwargs)
        enabled[0] = False
        return req

    monkeypatch.setattr(host.brain, "_request", _disable_mid_request)
    res = await host.complete_external_turn_check(
        lanlan_name="Lan",
        verdict="unable",
        task="查上海天气",
        user_text="帮我查上海天气",
        lang="zh",
        dispatch_generation=host.brain._dispatch_generation,
    )
    assert res.skipped == "disabled"
    assert res.action == ""
    assert llm.tiers() == []
    assert await outbox(host, "turn_notice") == []


async def test_r4_2_slow_judge_turn_anchors_ttl_at_check_turn_entry_and_expires(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    now = [1000.0]
    llm = FakeDecisionLLM(
        turn=[
            {"verdict": "promised", "scope": "settings", "task": "打开字幕"},
            {"verdict": "promised", "scope": "settings", "task": "打开字幕"},
        ],
    )
    host = _host(hosts, tmp_path, server, llm)
    monkeypatch.setattr(host.ledger, "_clock", lambda: now[0])

    # 1. Slow judge_turn (65s > 60s TTL) MUST expire and NOT emit self_settings_turn_check!
    orig_judge = host.brain._decision.judge_turn

    async def _slow_judge_expired(*args: Any, **kwargs: Any):
        verdict = await orig_judge(*args, **kwargs)
        now[0] += 65.0
        return verdict

    with monkeypatch.context() as patch:
        patch.setattr(host.brain._decision, "judge_turn", _slow_judge_expired)
        res_exp = await host.check_turn(
            lanlan_name="Lan",
            user_text="帮我打开悬浮字幕",
            reply_text="好的这就开",
            external_intent=0.9,
            lang="zh",
            event_id="ev-r4-2-slow-expired",
        )
    assert res_exp.skipped == "expired"
    assert res_exp.action == ""
    assert await outbox(host, "self_settings_turn_check") == []

    # 2. Slower-but-valid judge_turn (25s <= 60s TTL) MUST carry check_turn entry timestamp (not post-judge clock).
    t_entry = now[0]

    async def _slow_judge_within_ttl(*args: Any, **kwargs: Any):
        verdict = await orig_judge(*args, **kwargs)
        now[0] += 25.0
        return verdict

    with monkeypatch.context() as patch:
        patch.setattr(host.brain._decision, "judge_turn", _slow_judge_within_ttl)
        res_ok = await host.check_turn(
            lanlan_name="Lan",
            user_text="帮我打开悬浮字幕",
            reply_text="好的这就开",
            external_intent=0.9,
            lang="zh",
            event_id="ev-r4-2-anchored-ts",
        )
    assert res_ok.action == "handoff_settings"
    rows = await outbox(host, "self_settings_turn_check")
    assert len(rows) == 1
    assert rows[0].payload["created_at"] == t_entry


async def test_r4_5_external_turn_check_action_skips_notice_if_disabled_during_probe_or_match(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    enabled = [True]
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    monkeypatch.setattr(host.brain, "_is_enabled", lambda: enabled[0])

    # 1. Disabled while awaiting decision.probe() in unable branch -> skipped="disabled", 0 turn_notice!
    orig_probe = host.brain._decision.probe

    async def _disable_during_probe(*args: Any, **kwargs: Any):
        res = await orig_probe(*args, **kwargs)
        enabled[0] = False
        return res

    with monkeypatch.context() as patch:
        patch.setattr(host.brain._decision, "probe", _disable_during_probe)
        res_unable = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="unable",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
        )
    assert res_unable.skipped == "disabled"
    assert res_unable.action == ""
    assert await outbox(host, "turn_notice") == []

    # 2. Disabled while awaiting _match_record_status() in claimed_done branch -> skipped="disabled", 0 turn_notice!
    enabled[0] = True
    orig_match = host.brain._match_record_status

    async def _disable_during_match(*args: Any, **kwargs: Any):
        status = await orig_match(*args, **kwargs)
        enabled[0] = False
        return status

    with monkeypatch.context() as patch:
        patch.setattr(host.brain, "_match_record_status", _disable_during_match)
        res_claimed = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="claimed_done",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
        )
    assert res_claimed.skipped == "disabled"
    assert res_claimed.action == ""
    assert await outbox(host, "turn_notice") == []


async def test_r5_4_external_turn_check_action_skips_if_stopped_or_expired_during_probe_or_match(
    server, hosts, tmp_path, monkeypatch
):
    _weather(server)
    now = [2000.0]
    host = _host(hosts, tmp_path, server, FakeDecisionLLM())
    monkeypatch.setattr(host.ledger, "_clock", lambda: now[0])

    # 1. unable: stopped during probe -> skipped="stopped", 0 turn_notice.
    orig_probe = host.brain._decision.probe

    async def _stop_during_probe(*args: Any, **kwargs: Any):
        res = await orig_probe(*args, **kwargs)
        host.brain._dispatch_generation += 1
        return res

    with monkeypatch.context() as patch:
        patch.setattr(host.brain._decision, "probe", _stop_during_probe)
        res_unable_stop = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="unable",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
            created_at=now[0],
        )
    assert res_unable_stop.skipped == "stopped"
    assert res_unable_stop.action == ""
    assert await outbox(host, "turn_notice") == []

    # 2. unable: expired (>60s) during probe -> skipped="expired", 0 turn_notice.
    async def _expire_during_probe(*args: Any, **kwargs: Any):
        res = await orig_probe(*args, **kwargs)
        now[0] += 65.0
        return res

    with monkeypatch.context() as patch:
        patch.setattr(host.brain._decision, "probe", _expire_during_probe)
        res_unable_exp = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="unable",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
            created_at=now[0],
        )
    assert res_unable_exp.skipped == "expired"
    assert res_unable_exp.action == ""
    assert await outbox(host, "turn_notice") == []

    # 3. claimed_done: stopped during _match_record_status -> skipped="stopped", 0 turn_notice.
    orig_match = host.brain._match_record_status

    async def _stop_during_match(*args: Any, **kwargs: Any):
        status = await orig_match(*args, **kwargs)
        host.brain._dispatch_generation += 1
        return status

    with monkeypatch.context() as patch:
        patch.setattr(host.brain, "_match_record_status", _stop_during_match)
        res_claimed_stop = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="claimed_done",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
            created_at=now[0],
        )
    assert res_claimed_stop.skipped == "stopped"
    assert res_claimed_stop.action == ""
    assert await outbox(host, "turn_notice") == []

    # 4. claimed_done: expired (>60s) during _match_record_status -> skipped="expired", 0 turn_notice.
    async def _expire_during_match(*args: Any, **kwargs: Any):
        status = await orig_match(*args, **kwargs)
        now[0] += 65.0
        return status

    with monkeypatch.context() as patch:
        patch.setattr(host.brain, "_match_record_status", _expire_during_match)
        res_claimed_exp = await host.complete_external_turn_check(
            lanlan_name="Lan",
            verdict="claimed_done",
            task="查上海天气",
            user_text="帮我查上海天气",
            lang="zh",
            dispatch_generation=host.brain._dispatch_generation,
            created_at=now[0],
        )
    assert res_claimed_exp.skipped == "expired"
    assert res_claimed_exp.action == ""
    assert await outbox(host, "turn_notice") == []


async def test_r15_1_settings_cue_bypass_blocks_external_actions_and_fallback(server, hosts, tmp_path):
    _weather(server)
    llm = FakeDecisionLLM(
        turn=[
            {"verdict": "promised", "scope": "external", "task": "查上海天气"},
            {"verdict": "promised", "scope": "both", "task": "查上海天气并打开字幕"},
            {"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"},
            {"verdict": "promised", "scope": "external", "task": "查上海天气"},
            {"verdict": "promised", "scope": "settings", "task": "打开悬浮字幕"},
        ],
        fine=[pick_plugin("weather", "today", {"city": "Shanghai"})],
    )
    host = _host(hosts, tmp_path, server, llm)

    # 1. external_gate_passed=False + broad settings cue (not promoted by strict N.E.K.O. guard)
    #    -> enters judge_turn via settings cue, gets scope="external", then skipped="gate" with 0 dispatches.
    r_ext_blocked = await _check(
        host, "把Windows界面语言改成英文", "好的马上办", external_intent=0.01, event_id="ev-r15-ext-gate"
    )
    assert (r_ext_blocked.scope, r_ext_blocked.skipped, r_ext_blocked.action) == ("external", "gate", "")
    assert r_ext_blocked.model_calls == 1
    assert await host.ledger.select(lanlan_name="Lan") == []
    assert await outbox(host, "turn_notice") == []

    # 2. external_gate_passed=False + settings cue (no plugin keyword hit) -> scope="both"
    #    skips external half and hands off settings only.
    r_both_blocked = await _check(
        host, "帮我打开字幕顺便整理一下桌面", "好的我都办", external_intent=0.01, event_id="ev-r15-both-gate"
    )
    assert (r_both_blocked.scope, r_both_blocked.skipped, r_both_blocked.action) == (
        "both",
        "",
        "handoff_settings",
    )
    assert await host.ledger.select(lanlan_name="Lan") == []
    rows_after_both = await outbox(host, "self_settings_turn_check")
    assert len(rows_after_both) == 1
    assert rows_after_both[0].payload["event_id"] == "ev-r15-both-gate"
    assert rows_after_both[0].payload["allow_external_fallback"] is False

    # 3. external_gate_passed=False + settings cue -> scope="settings" passes allow_external_fallback=False.
    r_set_blocked = await _check(
        host, "帮我打开悬浮字幕", "好的马上开", external_intent=0.01, event_id="ev-r15-set-gate"
    )
    assert (r_set_blocked.scope, r_set_blocked.action) == ("settings", "handoff_settings")
    rows_after_set = await outbox(host, "self_settings_turn_check")
    assert len(rows_after_set) == 2
    assert rows_after_set[1].payload["allow_external_fallback"] is False

    # 4. external_gate_passed=True -> external dispatches normally and settings gets allow_external_fallback=True.
    r_ext_ok = await _check(
        host, "帮我查上海天气", "好的我去查", external_intent=0.9, event_id="ev-r15-ext-ok"
    )
    assert (r_ext_ok.scope, r_ext_ok.skipped, r_ext_ok.action) == ("external", "", "dispatched")
    await wait_status(host, r_ext_ok.receipt.commission_id, "done")

    r_set_ok = await _check(
        host, "帮我打开悬浮字幕", "好的马上开", external_intent=0.9, event_id="ev-r15-set-ok"
    )
    assert (r_set_ok.scope, r_set_ok.action) == ("settings", "handoff_settings")
    rows_final = await outbox(host, "self_settings_turn_check")
    assert len(rows_final) == 3
    assert rows_final[2].payload["allow_external_fallback"] is True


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


def _count_outbox_rows(db_path: Any, item_id: int) -> int:
    from contextlib import closing
    import sqlite3

    with closing(sqlite3.connect(db_path)) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM outbox WHERE id = ?", (item_id,)).fetchone()[0])
