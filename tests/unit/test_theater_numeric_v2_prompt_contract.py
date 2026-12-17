"""Verify the ordinary Actor keeps its six fields in the partitioned prompt."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

from services.theater.numeric_v2_budget import NUMERIC_V2_ACTOR_BUDGET_PROFILES
import pytest
from tests.utils.theater_prompt import serialized_prompt_tokens, prompt_payload

from services.theater import numeric_v2_actor
from services.theater.numeric_v2_prompt_mark import unmark_theater_system_prompt
from services.theater import numeric_v2_evaluator
from services.theater.numeric_v2_actor import NumericV2Actor, _turn_messages
from services.theater.numeric_v2_action_projection import project_player_action_result
from services.theater.numeric_v2_actor_output import (
    NumericV2ActorOutputError,
    _parse_actor_suggestions,
    _parse_output,
)
from services.theater.numeric_v2_cast import NumericV2CastProjection
from services.theater.numeric_v2_evaluator import _build_messages as _build_evaluator_messages
from services.theater.numeric_v2_evaluator import (
    NumericV2EvaluatorOutputError,
    _build_transition_judge_messages,
    _parse_transition_judge_output,
)
from services.theater.numeric_v2_evaluator import _parse_output as _parse_evaluator_output
from services.theater.numeric_v2_context import (
    scene_narrative_focus,
)
from services.theater.numeric_v2_runtime import NumericV2Engine, TurnRequestV2
from services.theater.numeric_v2_workflow import _prefilter_suggestion_candidates
from tests.utils.theater_prompt import pending_transition_text, prompt_payload
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_1_story, numeric_v2_story
from tests.unit.test_theater_numeric_v2_natural_ending import _engine as _ending_engine


def _session(engine: NumericV2Engine):
    """Build a minimal Session for the current v2.2 prompt contract."""

    return engine.create_session(
        session_id="prompt_contract",
        catgirl_binding={
            "catgirl_id": "catgirl:test",
            "catgirl_name": "测试猫娘",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "（抬眼）开场。", "suggested_inputs": []},
    )


def _story_state_at(session, revision: int) -> dict:
    """Synchronize story-state revision for manually constructed history snapshots."""  # noqa: DOCSTRING_CJK

    state = deepcopy(session.story_state)
    state["revision"] = revision
    return state


def _payload(messages):
    """Read the Human prompt's six-block JSON without depending on the message object's implementation."""

    return prompt_payload(messages[1].content)


def test_transition_source_may_be_empty_without_weakening_target_or_npc_delivery():
    prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘", phase="transition_compact",
    )
    assert "source_performance 必须提供" in prompt
    assert "source_performance 填空字符串，直接承接桥段" in prompt
    assert "target_performance 与 target_scene_narration 必须非空" in prompt
    assert "本轮直接询问在场 NPC 时，在 source_scene_narration 给出他的具体答复" in prompt
    assert numeric_v2_actor._ACTOR_STATE_RULE in prompt
    assert numeric_v2_actor._ACTOR_EXPRESSION_RULE not in prompt
    assert "opening_situation 中你自己的动作和对白交给 target_performance" in prompt


@pytest.mark.parametrize("phase", ["turn", "opening"])
def test_optional_transition_source_does_not_change_other_phase_response_rules(phase):
    prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘", phase=phase,
    )
    if phase == "turn":
        # Merged ordinary-turn contract keeps the old response/state obligations:
        # respond to the concrete object, never speak after dormancy, persona grants no new authority.
        assert "先回应 player_input 的具体对象" in prompt
        assert "失去意识、休眠或失声后不再说话" in prompt
        assert "人格影响判断与措辞，不增加身份、知识、能力或关系权限" in prompt
    else:
        assert "本次只生成玩家输入前的公开开场" in prompt
    assert "source_performance 填空字符串" not in prompt


@pytest.mark.parametrize("formal", [False, True])
def test_actor_keeps_per_turn_action_projection_after_system_rules(formal):
    engine = _ending_engine()
    session = _session(engine)
    systems = []
    marker = "\n本轮玩家动作结果投影（仅为约束，不是新增剧情）："
    for player_input in ("我先看看。", "（推门离开）明天见。"):
        outcome = engine.resolve_turn(
            session, TurnRequestV2("prefix", 0, player_input), (),
            scene_complete=formal, natural_ending_ready=formal,
        )
        messages = _turn_messages(
            engine, session, outcome, player_input, "克制", "测试猫娘", "哥哥",
        )
        system = unmark_theater_system_prompt(messages[0].content)
        assert system.count(marker) == 1
        prefix, projection = system.split(marker)
        assert projection.endswith("。")
        resolved = prompt_payload(projection[:-1])
        has_input_ref = False
        for row in (*resolved["confirmed_actions"], *resolved["future_references"]):
            if row.pop("evidence_ref", None) == "player_input":
                row["evidence_quote"] = player_input
                has_input_ref = True
        expected = project_player_action_result(player_input)
        if not formal and expected["player_left_current_scene"]:
            expected["confirmed_actions"] = []
            expected["has_confirmed_player_action"] = False
            expected.pop("player_left_current_scene")
        assert resolved == expected
        assert _payload(messages)["player_input"] == player_input
        if has_input_ref:
            assert prefix.endswith("evidence_ref 取 player_input 原话。")
            prefix = prefix.removesuffix("evidence_ref 取 player_input 原话。")
        systems.append(prefix)
    assert systems[0] == systems[1]


@pytest.mark.parametrize("response", ["刚才已经尝过水了。", "星纹已经接好，可以继续了。"])
@pytest.mark.parametrize("trim_history", [False, True])
def test_actor_evidence_dedup_follows_final_retained_history(response, trim_history):
    # Include full original text only once per turn/source; restore retrieved originals after older turns are packed out.
    evidence = [
        {"revision": 1, "source": "performance", "current_visit": True, "text": response},
        {"revision": 2, "source": "player_input", "current_visit": True, "text": "我记住了。"},
        {"revision": 0, "source": "performance", "current_visit": False, "text": "旧约定仍有效。"},
    ]
    history = [
        {"revision": 1, "player_input": "旧话题。" * (300 if trim_history else 1), "performance": response},
        {"revision": 2, "player_input": "我记住了。", "performance": "请按刚才的约定来。"},
    ]
    common = dict(
        system_prompt="承接历史。", human_prefix="上下文：\n",
        data=dict(role="猫娘", current_scene="场内", story_so_far="", pacing="回应", next_scene="", player_input="继续。"),
        evidence_records=evidence,
    )
    latest_only = numeric_v2_actor._fit_simple_turn_prompt_data(**common, history_rows=history[-1:], max_tokens=3000)
    limit = serialized_prompt_tokens("承接历史。", "上下文：\n" + numeric_v2_actor.render_prompt_context(latest_only))
    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        **common, history_rows=history, max_tokens=limit if trim_history else 3000,
    )
    text = fitted["story_so_far"]
    assert text.count(response) == 1
    assert text.count("我记住了。") == 1
    assert "旧约定仍有效。" in text
    assert ('"revision":1' in text) is trim_history
    assert ("旧话题。" in text) is not trim_history


def test_actor_evidence_preserves_other_sources_revisions_and_full_quotes():
    # Similar excerpts, identical sentences with different actors, and different turns must not be deleted as duplicate evidence.
    evidence = [
        {"revision": 1, "source": "performance", "current_visit": True, "text": "不能公开。"},
        {"revision": 2, "source": "performance", "current_visit": True, "text": "不能公开。"},
        {"revision": 2, "source": "performance", "current_visit": True, "text": "还不能公开，等对方确认后再说。"},
    ]
    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        system_prompt="承接历史。", human_prefix="上下文：\n",
        data=dict(story_so_far="", player_input="现在呢？"),
        history_rows=[{"revision": 2, "player_input": "不能公开。", "performance": "还不能公开"}],
        max_tokens=1000, evidence_records=evidence,
    )
    for item in evidence:
        assert json.dumps(item, ensure_ascii=False, separators=(",", ":")) in fitted["story_so_far"]


@pytest.mark.parametrize("retry_number", [1, 2, 3])
def test_repeat_retry_does_not_require_new_actions_or_facts(retry_number):
    from services.theater.numeric_v2_workflow import _output_retry_hint

    hint = _output_retry_hint(last_error_code="numeric_v2_actor_repeated_output", retry_number=retry_number, route_changed=False)
    assert "引入新的可见事实或行动" not in hint
    assert "换一个新的动作切入点" not in hint
    assert "至少改变回应角度和可见动作" not in hint
    assert "已发生" in hint
    assert "简短" in hint


@pytest.mark.parametrize("player_input", [
    "（拧紧水管接头）现在再试着开水看看。",
    "（轻轻按压星纹连接处）现在试着输送一点魔力。",
    "我准备拧紧水管接头，先找一下工具。",
    "我准备按压星纹连接处，先找一下材料。",
    "现在可以拧紧水管接头吗？",
    "现在可以按压星纹连接处吗？",
])
def test_partial_action_projection_keeps_raw_input_authority_in_every_consumer(player_input):
    # Empty extraction may follow explicit action, preparation, or questions alike; it cannot serve as a list denying authorization.
    projection = project_player_action_result(player_input)
    assert projection["confirmed_actions"] == []
    assert projection["has_confirmed_player_action"] is False
    engine = _ending_engine()
    session = _session(engine)
    ordinary = engine.resolve_turn(session, TurnRequestV2("ordinary", 0, player_input), ())
    formal = engine.resolve_turn(
        session, TurnRequestV2("formal", 0, player_input), (),
        scene_complete=True, natural_ending_ready=True,
    )
    assert formal.session.current_node_id != session.current_node_id
    calls = [_build_evaluator_messages(engine, session, player_input)]
    for outcome in (ordinary, formal):
        calls.append(_turn_messages(
            engine, session, outcome, player_input, "克制", "测试猫娘", "哥哥",
            player_action_projection=projection,
        ))
        calls.append(_build_transition_judge_messages(
            engine, session, player_input=player_input,
            actor_performance={"performance": "我会核对实际情况。", "suggested_inputs": []},
            player_action_projection=projection,
            transition_outcome=outcome if outcome is formal else None,
        )[0])

    for messages in calls:
        system = messages[0].content
        assert prompt_payload(messages[1].content)["player_input"] == player_input
        assert system.count("不是完整行动清单") == 1
        assert "只表示未提取到对应证据" in system
        assert "仍按 player_input 和已提交历史核对" in system
        assert "future_references" in system
        if "【回应与行动】" in system:
            assert "考虑、准备、询问、假设和有条件的未来意愿仍不算完成" in system
            assert "尝试也不保证未知的成功结果" in system
            assert "不扩展到其他对象、额外操作或后续承诺" in system
        else:
            assert "提问、准备、假设与尝试不证明完成" in system
            assert "不能推定未知成功、额外动作或跨阶段授权" in system
        assert "投影没有列出的" not in system
        assert "投影未列出的" not in system


@pytest.mark.parametrize("scene_complete", [False, True])
def test_closure_signal_is_defined_only_for_review_that_receives_it(scene_complete):
    engine = _ending_engine()
    session = _session(engine)
    outcome = engine.resolve_turn(
        session, TurnRequestV2("formal", 0, "谢谢你。"), (),
        scene_complete=True, natural_ending_ready=True,
    )
    for transition_outcome in (None, outcome):
        messages = _build_transition_judge_messages(
            engine, session, player_input="谢谢你。", scene_complete=scene_complete,
            actor_performance={"performance": "我也很高兴。", "suggested_inputs": []},
            transition_outcome=transition_outcome,
        )[0]
        data = prompt_payload(messages[1].content)
        if transition_outcome is None:
            assert data["natural_closure_signal"] is scene_complete
            assert "natural_closure_signal 来自前置判定的 scene_complete" in messages[0].content
            assert "true 表示可能适合收束，false 表示未给出该信号" in messages[0].content
            assert "不证明目标完成、不授权换场，也不能单独据此判正文违规" in messages[0].content
        else:
            assert "natural_closure_signal" not in data
            assert "natural_closure_signal" not in messages[0].content


def test_numeric_v2_turn_prompt_keeps_six_fields_in_partition_order():
    # The six existing fields are grouped for display, with current input last.
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("six_blocks", 0, "我先听你把话说完。"),
        (),
        scene_complete=False,
    )

    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我先听你把话说完。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    payload = _payload(messages)

    assert list(payload) == [
        "role", "current_scene", "pacing", "next_scene", "story_so_far", "player_input",
    ]
    assert next(line for line in payload["current_scene"].splitlines() if line.startswith("本幕首次入场时")).endswith("雨后的花店门铃轻轻响起。")
    assert "玩家 | 我先听你把话说完。" not in payload["story_so_far"]
    assert "开场" in payload["story_so_far"]
    assert "event:scene.entered:start:r0" not in payload["story_so_far"]
    assert "event:scene.entered:start:r0" in session.story_state["facts"]
    assert "当前是第 1 回合" in payload["pacing"]
    assert "推荐 4 回合" in payload["pacing"]
    # Declare the general contract only in System; pacing no longer duplicates all fact/action rules.
    assert "推进当前核心因果" in messages[0].content
    assert "在场NPC的问答、接物、拒绝或缺项在scene_update明写姓名或身份与具体回应" in messages[0].content
    assert "不能以神情或你的代答替代" in messages[0].content
    assert "NPC仍受自身权限和前提约束" in messages[0].content
    assert "不从检查、猜测或问句补造线索、技术、未知路径或成败" in messages[0].content
    assert "同地的新时段、阶段或结局" in messages[0].content
    assert "‘我’可省略" in messages[0].content
    assert "一个完整的核心因果" not in payload["pacing"]
    assert payload["player_input"] == "我先听你把话说完。"
    assert "player_action_projection" in messages[0].content
    assert "scene_horizon" not in payload
    assert "current_story_beat" not in payload
    assert "先回应 player_input 的具体对象" in messages[0].content
    assert "performance 只写你的回应" in messages[0].content
    assert "当前幕已出现 NPC 的动作或回应，写入 scene_update" in messages[0].content
    assert "尝试也不保证未知的成功结果" in messages[0].content
    assert "未知或越界明确说明" in messages[0].content
    assert "未知或越界明确说明" in messages[0].content
    assert "不补玩家心理、发言、重要操作、选择、承诺或新交接" in messages[0].content
    assert messages[0].content.count("performance 只写你的回应") == 1
    assert "不扩展到其他对象、额外操作或后续承诺" in messages[0].content
    assert "已决定且无需新选择的连续过程一次完成" in messages[0].content
    assert "真实选择" in messages[0].content
    assert "作者明确分阶段或禁止当前公开时不可合并" in messages[0].content
    assert "未发生内容不作知识、环境事实或完成结果" in messages[0].content
    assert "current_scene是作者规划" in messages[0].content
    assert "别把临时细节变成必须办理的手续" in messages[0].content
    assert "普通行动完成只让出口成熟，不自动换场" in messages[0].content
    assert "前提须由指定主体公开成立" in messages[0].content
    assert "不从检查、猜测或问句补造线索、技术、未知路径或成败" in messages[0].content
    assert "停在玩家可撤回、下一阶段尚未发生的位置" in messages[0].content


def test_numeric_v2_prompts_do_not_embed_story_specific_playbooks():
    """Keep runtime prompts generic instead of accumulating script-specific action lists from historical stories."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    texts = [
        numeric_v2_actor._system_prompt(
            catgirl_name="测试猫娘",
            phase="turn",
        ),
        numeric_v2_actor._system_prompt(
            catgirl_name="测试猫娘",
            phase="transition_compact",
        ),
        numeric_v2_actor._soft_pacing(
            {"min_turns": 1, "recommended_turns": 3},
            5,
        )["instruction"],
        numeric_v2_actor._suggestion_fill_messages(
            catgirl_name="测试猫娘",
            performance={"performance": "（抬眼）当前结果已经出现。"},
            player_input="我继续。",
            max_tokens=1800,
        )[0].content,
        _build_evaluator_messages(
            engine,
            session,
            "我开始处理眼前的事情。",
        )[0].content,
        _build_transition_judge_messages(
            engine,
            session,
            actor_performance={
                "performance": "（看向出口）要现在结束这一阶段吗？",
                "suggested_inputs": [
                    "（点头）好，现在结束。",
                    "（摇头）我想继续留在这里。",
                ],
            },
            player_input="我想听听你的建议。",
        )[0][0].content,
    ]
    forbidden_fragments = (
        "导出进度、接口稳定、散热、备份、哈希",
        "低功耗、充电、传感器",
        "找地方睡觉",
        "盖好毯子",
        "拉紧绳索",
        "持续进水",
        "卡扣、暗门",
        # Specific places, characters, and devices from current stress-test scripts/fixed evaluations must not enter generic prompts.
        "零号日志",
        "00-Aoi",
        "医疗站",
        "地下信标室",
        "屏蔽走廊",
        "巡逻机",
        "横梁",
        "阅览室",
        "档案室",
        "维修间",
        "掌纹区",
        "街边店铺",
        "茶店",
        "公寓",
        "展厅",
        "铭牌",
        "照片年份",
        "今天的核对算完成了吧",
        "玩家说“我签”",
    )

    for prompt in texts:
        for fragment in forbidden_fragments:
            assert fragment not in prompt

    combined = "".join(texts)
    assert "已发生事实" in combined
    assert "真实选择" in combined
    assert "可撤回" in combined
    assert "互动阶段" in combined


def test_numeric_v2_opening_suggestions_only_use_visible_opening_facts():
    """Initial suggestions must not assign the player locations, identities or states absent from the opening."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    messages = numeric_v2_actor._opening_messages(
        engine,
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    instruction = messages[0].content

    assert "开场推荐只能使用本次可见开场已经建立" in instruction
    assert "不得把相似但未声明的地点标签" in instruction


def test_numeric_v2_prompts_separate_direct_stage_attempt_from_its_result():
    """Preserve result boundaries for new settings or explicit prohibitions; scene splitting must not deny actions already completed in the same place."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（看向玩家）要现在结束这一阶段吗？",
            "suggested_inputs": ["（点头）好，现在结束。"],
        },
        player_input="我准备结束这里的互动。",
    )[0][0].content

    assert "新地点、时段或受禁令约束的阶段等正式换幕" in actor_prompt
    assert "不再次要求执行" in actor_prompt
    assert "也不把物件退回操作前" in actor_prompt
    assert "普通换幕须接受或主动请求已公开安排" in actor_prompt
    assert "同一地点、对象工具及必要前提已经具备的连续动作" in actor_prompt
    assert "边界前准备、提议与未来邀请不属已越界" in judge_prompt
    assert "新地点、新时段或受明确禁令约束的后续结果仍不能凭玩家尝试提前播放" in judge_prompt
    assert "同地可执行动作按玩家本轮授权承接，不因分节点安排误报" in judge_prompt
    assert "suggested_inputs 是尚未选择的未来候选" in judge_prompt


def test_numeric_v2_prompts_reject_assumed_new_stage_without_story_playbook():
    """Free input cannot establish a new place or time as fact; review must still detect invitations that depart from the plan."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "我们去一个当前事实未建立的新地点。",
            "suggested_inputs": ["（迈步）好，现在过去。"],
        },
        player_input="我跟上。",
    )[0][0].content

    assert "不把邀约当作接受、离开或抵达" in actor_prompt
    assert "新地点、时段或受禁令约束的阶段等正式换幕" in actor_prompt
    assert "明确邀请进入其他地点/时段/阶段，即使方向错误也为 true" in judge_prompt
    assert "提议方向错误只影响 valid，不等于正文已经越界" in judge_prompt
    assert "valid 只核对这条邀请能否兑现既有出口" in judge_prompt
    assert "程序已按当前状态判定该出口可用" in judge_prompt
    assert "作者方向、next_scene_direction 和按钮自身不能充当玩家已知证据" in judge_prompt
    # Independent opening facts are directly usable; acquisition processes still awaiting performance are not established facts.
    assert "获准角色行为不必先出现在历史中" in judge_prompt
    assert "正文已有合法邀请时，接受、拒绝、暂缓及当前幕旁支都可保留" in judge_prompt


def test_numeric_v2_prompts_match_boundaries_by_actor_object_action_and_stage():
    """Similar verbs must not conflate player actions, character actions or distinct objects during review."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（看向结果）这一步已经完成。",
            "suggested_inputs": ["（收回手）我想看看接下来的变化。"],
        },
        player_input="（完成手里的动作）好了。",
    )[0][0].content

    assert "正文可承接该动作及其直接结果" in actor_prompt
    assert "不再次要求执行" in actor_prompt
    assert "先确定本次是谁对哪个对象实施了什么" in judge_prompt
    assert "只约束同一主体、对象、动作和阶段" in judge_prompt
    assert "当前角色或 NPC 自主执行各自行为均不属代做" in judge_prompt
    assert "当前幕明确授权的行为与结果仍属当前幕" in judge_prompt


def test_numeric_v2_prompts_do_not_treat_last_source_action_as_transition():
    """Finishing the scene's final prerequisite still requires publicly proposing the actual next stage."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（看向当前结果）这一步完成了。",
            "suggested_inputs": ["（完成当前动作）好了。"],
        },
        player_input="我来完成当前动作。",
    )[0][0].content

    assert "普通行动完成只让出口成熟，不自动换场" in actor_prompt
    assert "结果成立、有口头邀请权限且安排尚未公开时" in actor_prompt
    assert "只邀请执行出口之前的其他动作、仅完成前置条件、泛问或只有按钮提出都为 false" in judge_prompt
    assert "无正文提议时为 false" in judge_prompt


def test_numeric_v2_prompts_keep_prerequisites_and_future_offers_in_separate_fields():
    """Author premises constrain the Actor; review must not mistake future proposals for results already played."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（停在当前阶段）我们现在开始下一步，好吗？",
            "suggested_inputs": ["（确认后开始）现在开始吧。"],
        },
        player_input="我们现在就开始。",
    )[0][0].content

    assert "前提须由指定主体公开成立" in actor_prompt
    assert "不以其他主体、沉默或依赖动作代替" in actor_prompt
    assert "同一主体可在一轮内按可见先后完成前提与依赖动作" in actor_prompt
    assert "作者明确分阶段或禁止当前公开时不可合并" in actor_prompt
    assert "不能仅因作者把该动作安排在下一节点" in actor_prompt
    assert "只省略、延后目标或写成未完成不是违规" in judge_prompt
    assert "不评剧情完成度" in judge_prompt
    assert "作者合同的‘你/你的’指玩家" in judge_prompt
    assert "同一主体可在同一回应先明确建立前提再执行自己的动作" in judge_prompt
    assert "明确的阶段、时点和禁止披露要求不可合并" in judge_prompt
    assert "有依据且保留归属的未决判断可作对白" in judge_prompt
    assert "人物预测不禁止礼貌尝试；禁令、条件与明确拒绝仍有效" in judge_prompt
    # Ordinary direct execution can establish completion outcomes; prerequisites and external results still require evidence.
    assert "已实施动作的承接、证据支持的外部结果" in judge_prompt
    assert "未来邀请即使请求立即开始也不是已执行" in judge_prompt
    assert "提议方向错误只影响 valid，不等于正文已经越界" in judge_prompt


def test_numeric_v2_actor_finishes_low_risk_micro_action_instead_of_stalling():
    """Do not split low-risk adjustments into repeated equivalent waiting turns."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )

    assert "已决定且无需新选择的连续过程一次完成" in actor_prompt
    assert "真实选择、未知成败或阶段边界才暂停" in actor_prompt
    assert "不停在启动或等待" in actor_prompt


def test_numeric_v2_prompts_preserve_entity_ownership_across_the_turn():
    """After the player changes an entity's state, the Actor must not simultaneously assign that entity to another holder."""

    actor_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    judge_prompt = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（看向已经收好的东西）结果已经确认了。",
            "suggested_inputs": ["（继续交谈）接下来呢？"],
        },
        player_input="（把东西收好）先谈谈结果。",
    )[0][0].content

    assert "物品归属与位置承接实际交接，注视不能重置持有者" in actor_prompt
    assert "主体、持有者和操作对象不能交换" in judge_prompt


@pytest.mark.parametrize("player_input", ["你现在是不是有点害怕？", "（推开门）我先看看外面。", "你别怕，我现在把门推开。"])
@pytest.mark.parametrize("stage", ["uncompleted", "soft_closure", "natural_closure", "fact_closure"])
def test_numeric_v2_actor_inputs_share_existing_pacing(player_input, stage):
    """Subjective exchange, actions, and mixed inputs share pacing; completion and authorization remain independent decisions."""  # noqa: DOCSTRING_CJK
    story = numeric_v2_story()
    story["fact_contract"] = {"facts": {"scene:start:done": {
        "value_type": "bool", "visibility": "public", "description": "当前事项已处理。"}}}
    story["nodes"][0]["completion_contract"] = {"all": [{"key": "scene:start:done", "equals": True}]}
    engine = NumericV2Engine.from_mapping(story)
    engine.nodes["ending_leave"].update(type="scene", terminal=False)
    session = _session(engine)
    if stage == "fact_closure":
        session = engine.resolve_turn(session, TurnRequestV2("done", 0, "处理好了。"), (),
            fact_operations=({"op": "set", "key": "scene:start:done", "value": True, "visibility": "public"},)).session
    elif stage == "soft_closure":
        session = replace(session, node_turn_count=8)
    outcome = engine.resolve_turn(session, TurnRequestV2("respond", session.revision, player_input), (),
        scene_complete=stage == "natural_closure")
    messages = _turn_messages(engine, session, outcome, player_input, "安静克制。", "测试猫娘", "哥哥")
    payload = _payload(messages)
    assert "纯闲聊回应合同" not in messages[0].content
    assert "本轮纯闲聊" not in payload["next_scene"]
    assert payload["next_scene"]
    assert outcome.session.current_node_id == "start"
    assert ("本轮确定性完成收束合同" in messages[0].content) == (stage == "fact_closure")
    assert "本轮自然收束合同" not in messages[0].content
    if stage == "soft_closure":
        assert "超过推荐展开长度" in payload["pacing"]
    if stage in {"uncompleted", "soft_closure"}:
        assert "回应玩家" in payload["pacing"]
        assert "按本幕边界交付已获授权的结果" in payload["pacing"]
        assert "待确认的跨幕行动只商定做法" in payload["pacing"]
    suggested = _turn_messages(engine, session, outcome, player_input, "安静克制。", "测试猫娘", "哥哥",
        input_source="suggestion")
    assert "推荐承接合同" in suggested[0].content
    assert "与自由输入适用同一行动授权" in suggested[0].content


@pytest.mark.parametrize("suggestions_only", [False, True])
def test_numeric_v2_suggestion_prompts_preserve_current_action_roles(suggestions_only):
    """Neither ordinary suggestions nor lightweight refill may assign the neko's duties or possessions to the player."""

    if suggestions_only:
        messages = numeric_v2_actor._suggestion_fill_messages(
            catgirl_name="测试猫娘",
            performance={
                "performance": "（站稳在窗边）我来展示花束，你拿着相机就好。",
            },
            player_input="（举起相机）这个位置可以吗？",
            max_tokens=1800,
        )
        payload = prompt_payload(messages[1].content)
        assert "我来展示花束" in payload["visible_performance"]
        assert payload["player_input"] == "（举起相机）这个位置可以吗？"
        system_prompt = messages[0].content
        assert "由玩家持有或可直接取得" in system_prompt
    else:
        system_prompt = numeric_v2_actor._system_prompt(
            catgirl_name="测试猫娘",
            phase="turn",
        )
        assert "物品归属与位置承接实际交接，注视不能重置持有者" in system_prompt

    assert ("不能把当前角色正在做的动作误写成玩家已在做" in system_prompt
            if suggestions_only else "不把你的动作、职责或所持物转给玩家" in system_prompt)
    assert "不能接管你正在做的动作" not in system_prompt


def test_numeric_v2_retry_places_correction_last_without_progress_pressure():
    """Ordinary rewrites focus on correction, retaining six blocks and attempt limits without also demanding delivery or closure."""

    # Normal-act exits still require public proposals; endings use an independent ending gate.
    engine = _ending_engine(ordinary=True)
    session = replace(_session(engine), node_turn_count=5)
    player_input = "（举起相机对焦）这个角度可以吗？"
    outcome = engine.resolve_turn(
        session, TurnRequestV2("retry_prompt_priority", 0, player_input), (),
        scene_complete=True,
    )
    retry_hint = "删除未按快门却已经生成照片的冲突，保留对构图问题的回应。"
    for hint in ("", retry_hint):
        messages = _turn_messages(
            engine, session, outcome, player_input, "安静而认真。", "测试猫娘", "哥哥",
            retry_hint=hint,
        )
        payload = _payload(messages)
        assert list(payload) == [
            "role", "current_scene", "pacing", "next_scene", "story_so_far", "player_input",
        ]
        assert payload["player_input"] == player_input
        assert "当前是第 6 回合" in payload["pacing"]
        assert "本幕推荐 4 回合" in payload["pacing"]
        if hint:
            assert unmark_theater_system_prompt(messages[0].content).endswith(numeric_v2_actor.prompt_data_block("本轮重试反馈", {"retry_hint": retry_hint}))
            assert "本轮自然收束合同" not in messages[0].content
            assert "直接交付这个行动" not in payload["pacing"]
            assert "自然收束信号" not in payload["pacing"]
            assert "提出具体收束行动" not in payload["pacing"]
            assert "核心冲突尚未清楚时先交付关键事实" not in payload["pacing"]
        else:
            assert "按自然收束合同回应" in payload["pacing"]
            assert "本轮自然收束合同" in messages[0].content
            assert "玩家明确暂缓或还有必须先答的独立问题时留在本幕" in messages[0].content
            assert "其他情况在 transition_offer 提出 next_scene 支持的具体跨阶段行动" in messages[0].content
            assert "核心冲突尚未清楚时先交付关键事实" not in payload["pacing"]


def test_formal_retry_keeps_correction_after_all_contracts():
    from tests.unit.test_theater_numeric_v2_player_transition import initiation_case
    case = initiation_case()
    engine, session = case["engine"], case["session"]
    turn = TurnRequestV2("formal-repair", session.revision, "带路吧。")
    outcome = engine.resolve_turn(session, turn, (), transition_intent="initiate")
    assert outcome.ledger_event["from_node_id"] != outcome.ledger_event["to_node_id"]
    hint = "只修bridge_scene_narration，不把目标开场挪入桥段；原稿仍未提交。"
    messages = _turn_messages(engine, session, outcome, turn.message,
                             "温和。", "测试猫娘", "哥哥", retry_hint=hint)
    assert unmark_theater_system_prompt(messages[0].content).endswith(numeric_v2_actor.prompt_data_block("本轮重试反馈", {"retry_hint": hint}))
    assert messages[0].content.count(hint) == 1


def test_numeric_v2_actor_turns_natural_closure_into_offer_without_auto_advance():
    """Natural closure requires a public proposal; scene_complete is not automatic transition authorization."""

    # Normal-act exits still require public proposals; endings use an independent ending gate.
    engine = _ending_engine(ordinary=True)
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2(
            "natural_closure",
            0,
            "（闭上眼睛）今晚就先休息吧。",
            input_source="suggestion",
        ),
        (),
        scene_complete=True,
    )
    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "（闭上眼睛）今晚就先休息吧。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
        input_source="suggestion",
    ))

    assert outcome.ledger_event["from_node_id"] == outcome.ledger_event["to_node_id"]
    assert "按自然收束合同回应，不自动换幕" in payload["pacing"]
    assert "核心冲突尚未清楚" not in payload["pacing"]


def test_numeric_v2_transition_suggestion_fill_drops_consumed_source_input():
    """Refill missing suggestions after formal transition from the target opening alone, without reviving consumed source-scene input."""

    messages = numeric_v2_actor._suggestion_fill_messages(
        catgirl_name="测试猫娘",
        performance={
            "segments": [
                {"phase": "source_response", "performance": "晚安。"},
                {"phase": "transition_bridge", "scene_narration": "一夜过去。"},
                {
                    "phase": "target_opening",
                    "scene_narration": "清晨，玩家正在打扫房间。",
                    "performance": "别碰那些纸箱。",
                },
            ],
        },
        player_input="（闭上眼睛）晚安。",
        max_tokens=1800,
        after_scene_change=True,
    )
    payload = prompt_payload(messages[1].content)

    assert payload["player_input"] == ""
    assert "清晨，玩家正在打扫房间" in payload["visible_performance"]
    assert "一夜过去" not in payload["visible_performance"]
    assert "不得继续回应旧幕输入" in messages[0].content


def test_numeric_v2_repeated_long_clause_is_rejected_without_fuzzy_semantics():
    """Reusing the main threat sentence verbatim after changing the opening is still high-confidence mechanical repetition."""  # noqa: DOCSTRING_CJK

    previous = {
        "performance": "（别过脸）哼，睡你的觉去。要是敢打呼噜吵到人家，明天就把你扔出去。",
    }
    repeated = {
        "performance": "（敲了敲纸箱）哼，算你识相。要是敢打呼噜吵到人家，明天就把你扔出去。",
    }
    persona_only = {
        "performance": "（抱紧纸箱）哼，算你识相。今晚风小了些，人家也终于能安静吃完东西了。",
    }

    assert numeric_v2_actor._is_repeated_performance(repeated, previous) is True
    assert numeric_v2_actor._is_repeated_performance(persona_only, previous) is False


def test_numeric_v2_short_dialogue_repeat_is_allowed_only_without_scene_update():
    """Short goodbye dialogue may repeat naturally, but repeated bodies with scene narration must still be blocked."""  # noqa: DOCSTRING_CJK

    assert numeric_v2_actor._is_short_stable_dialogue({
        "performance": "明天见。",
    }) is True
    assert numeric_v2_actor._is_short_stable_dialogue({
        "performance": "明天见。",
        "scene_narration": "店内重新安静下来。",
    }) is False
    assert numeric_v2_actor._is_short_stable_dialogue({
        "performance": "这是一段超过短确认范围的完整回应，请继续。",
    }) is False


def test_numeric_v2_earlier_repeat_is_scoped_to_current_scene_visit():
    """Identical dialogue on another scene visit must not count as mechanical repetition in this act."""  # noqa: DOCSTRING_CJK

    session = SimpleNamespace(
        current_node_id="mainline_02",
        revision=8,
        node_turn_count=1,
        opening_performance={"performance": "（挥手）明天见。"},
        performance_history=(
            {
                "performance": "（挥手）明天见。",
                "from_node_id": "mainline_01",
                "to_node_id": "mainline_01",
                "timeline_projection": {
                    "scene_scope": {"visit_id": "mainline_01:r0"},
                },
            },
            {
                "performance": "（推门）我回来了。",
                "from_node_id": "mainline_01",
                "to_node_id": "mainline_02",
                "timeline_projection": {
                    "scene_scope": {"visit_id": "mainline_02:r7"},
                },
            },
        ),
    )

    assert numeric_v2_actor._repeats_earlier_session_performance(
        {"performance": "（挥手）明天见。"},
        session,
        route_changed=False,
    ) is False


@pytest.mark.asyncio
async def test_numeric_v2_actor_accepts_stable_confirmation_for_repeated_input(monkeypatch):
    """A repeated player input can keep a short confirmation without special retry hints."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=1,
        performance_history=({
            "revision": 1,
            "from_node_id": "start",
            "to_node_id": "start",
            "input_text": "我想听听你的感受。",
            "performance": "（轻轻摇头）我只是觉得心里空落落的，好像有什么很重要的东西怎么也想不起来。",
        },),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("chat_repeat", 1, "那你现在是什么感受？"),
        (),
        scene_complete=False,
    )
    actor = NumericV2Actor(object())

    async def fake_invoke(_messages, **_kwargs):
        return {
            "performance": "（轻轻摇头）我只是觉得心里空落落的，好像有什么很重要的东西怎么也想不起来。",
            "suggested_inputs": [
                "（坐在一旁）你愿意再说一点吗？",
                "（轻轻点头）我们也可以安静待一会儿。",
            ],
            "transition_offered": False,
        }

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    result = await actor.generate_turn(
        engine=engine,
        session=session,
        outcome=outcome,
        player_input="我想听听你的感受。",
        character_profile="安静克制，习惯用短句回应。",
    )

    assert "心里空落落的" in result["performance"]
    assert result["transition_offered"] is False


@pytest.mark.asyncio
async def test_numeric_v2_actor_tags_previous_performance_repeat(monkeypatch):
    """Repetition-guard exceptions carry source labels without including body text."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=1,
        performance_history=({
            "revision": 1,
            "from_node_id": "start",
            "to_node_id": "start",
            "input_text": "我想听听你的感受。",
            "performance": "（轻轻摇头）我只是觉得心里空落落的，好像有什么很重要的东西怎么也想不起来。",
        },),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("new_input", 1, "那你现在是什么感受？"),
        (),
        scene_complete=False,
    )
    actor = NumericV2Actor(object())

    async def fake_invoke(_messages, **_kwargs):
        return {
            "performance": "（轻轻摇头）我只是觉得心里空落落的，好像有什么很重要的东西怎么也想不起来。",
            "suggested_inputs": [],
            "transition_offered": False,
        }

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    with pytest.raises(NumericV2ActorOutputError) as raised:
        await actor.generate_turn(
            engine=engine,
            session=session,
            outcome=outcome,
            player_input="那你现在是什么感受？",
            character_profile="安静克制，习惯用短句回应。",
        )

    assert raised.value.args == ("numeric_v2_actor_repeated_output",)
    assert raised.value.repetition_guard == "previous_performance"
    assert "心里空落落" not in str(raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('copied_phase', ['source_response', 'target_opening'])
@pytest.mark.parametrize('target_text', [
    '（望着晚霞）你看这颜色，像是打翻了调色盘一样。',
    '（意识在强光中彻底涣散，身体重量完全交由你支撑，电子眼的光芒熄灭成两点死灰）……好吵……安静了。',
])
async def test_actor_rejects_copied_transition_segment(monkeypatch, target_text, copied_phase):
    """Fresh text in one segment cannot hide an exact replay in the other."""
    engine = _ending_engine()
    session = replace(
        _session(engine), revision=1,
        story_state=_story_state_at(_session(engine), 1), node_turn_count=1,
        performance_history=({
            "revision": 1, "from_node_id": "start", "to_node_id": "start",
            "input_text": "我们到了。", "performance": target_text,
        },),
    )
    outcome = engine.resolve_turn(
        session, TurnRequestV2("closing_copy", 1, "看到这一幕全值了。"), (),
        scene_complete=True, natural_ending_ready=True,
    )
    actor = NumericV2Actor(object())

    async def invoke(_messages, **_kwargs):
        return {"segments": [
            {"phase": "source_response", "performance": target_text if copied_phase == 'source_response' else (
                "（转头看向你）气喘吁吁换来满眼晚霞，确实是稳赚不赔的买卖。"
                "刚才走过的那段陡坡现在也成了有趣的回忆，晚风正好让人慢慢平复呼吸。"
            )},
            {"phase": "transition_bridge", "scene_narration": "你们安静地站在护栏前。"},
            {"phase": "target_opening", "performance": target_text if copied_phase == 'target_opening' else '（望向山下）这一路值得。'},
        ], "suggested_inputs": []}

    monkeypatch.setattr(actor, "_invoke", invoke)
    with pytest.raises(NumericV2ActorOutputError) as raised:
        await actor.generate_turn(engine=engine, session=session, outcome=outcome,
                                  player_input="看到这一幕全值了。", character_profile="温和克制。")
    assert raised.value.repetition_guard == ('transition_source' if copied_phase == 'source_response' else 'transition_target')


def test_numeric_v2_transition_prompt_preserves_causal_order_and_abstract_boundaries():
    """Formal transitions must not skip target-act prerequisites or arbitrarily concretize abstract states."""  # noqa: DOCSTRING_CJK

    system = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="transition_compact",
    )

    assert "作者剧情方向是导演信息" in system
    assert "明确的因果先后不能倒置" in system
    assert "共用开场只交付与已提交历史及前段结果相容的状态" in system
    assert "备用方案和道具用途不证明本路已启用" in system
    assert "后段承接前段已完成结果，不重做或重分配归属" in system
    assert "环境/NPC与自身表演分别写目标旁白和target_performance" in system
    assert "作者只给出抽象状态或待确认事项时，不得自行具体化" in system


def test_numeric_v2_turn_prompt_keeps_opening_and_complete_scene_direction():
    """The current act cannot retain only its opening image, or long/off-topic conversations lose the author's causal thread."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["start"]["story_beat"]["opening_scene"] = "雨后的花店门铃轻轻响起。"
    engine.nodes["start"]["story_beat"]["summary"] = (
        "小岚先回应重逢，再围绕仍未拆开的旧信与玩家商量下一步。"
    )
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("complete_scene_direction", 0, "我先听你把话说完。"),
        (),
        scene_complete=False,
    )

    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我先听你把话说完。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    payload = _payload(messages)

    assert next(line for line in payload["current_scene"].splitlines() if line.startswith("本幕首次入场时")).endswith("雨后的花店门铃轻轻响起。")
    assert "本幕完整剧情方向（自然演绎，不是任务清单，也不是已发生事实）" in payload["current_scene"]
    assert "围绕仍未拆开的旧信" in payload["current_scene"]


def test_numeric_v2_turn_prompt_keeps_permissions_as_options_and_hard_boundaries():
    """Ordinary Actor retains performance prohibitions/factual boundaries without reciting the allowed list every turn."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["start"]["story_beat"]["acting_contract"] = {
        "allowed_behaviors": ["回应旧信的来历后保留自己的判断。"],
        "forbidden_behaviors": ["不得主动拥抱或把戒备写成依赖。"],
    }
    engine.nodes["start"]["story_beat"]["character_state"] = {
        "scene_boundaries": ["不得在玩家选择前离开花店。"],
    }
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("acting_boundaries", 0, "我会保持距离。"),
        (),
        scene_complete=False,
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我会保持距离。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "本幕明确允许的演绎边界" not in payload["role"]
    assert "回应旧信的来历后保留自己的判断" in payload["role"]
    assert "可选权限，不是待办或已完成事实" in payload["role"]
    assert "不得主动拥抱或把戒备写成依赖" not in payload["role"]
    assert "不得在玩家选择前离开花店" not in payload["role"]
    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我会保持距离。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    assert "以下为本轮作者硬边界" in messages[0].content
    assert "不得主动拥抱或把戒备写成依赖" in messages[0].content
    assert "不得在玩家选择前离开花店" in messages[0].content


def test_numeric_v2_turn_prompt_distinguishes_entry_state_from_committed_changes():
    """Author entrance snapshots must not overwrite actual changes; persistent identity, abilities and hard boundaries remain."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    beat = engine.nodes["start"]["story_beat"]
    beat["catgirl_situation"] = "她在门边等待。"
    beat["character_state"] = {
        "catgirl_state": "她站在门边，手中没有物品。",
        "player_state": "玩家站在柜台旁。",
        "environment_state": "旧信仍未拆开。",
        "scene_boundaries": ["不得在玩家选择前离开花店。"],
    }
    beat["acting_contract"] = {
        "cognition_state": "normal",
        "memory_state": "available",
        "assertable_self_facts": ["她能辨认自己的笔迹。"],
        "forbidden_behaviors": ["不得主动拥抱。"],
    }
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=1,
        performance_history=({
            "revision": 1,
            "from_node_id": "start",
            "to_node_id": "start",
            "input_text": "我把旧信拆开，放在窗边桌上。",
            "scene_narration": "拆开的旧信放在窗边桌上。",
            "performance": "（走到窗边坐下）现在可以一起看了。",
        },),
    )
    player_input = "我先读第一行。"
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("entry_state_is_not_current_state", 1, player_input),
        (),
        scene_complete=False,
    )
    messages = _turn_messages(
        engine, session, outcome, player_input,
        "安静克制，习惯用短句回应。", "测试猫娘", "哥哥",
    )
    payload = _payload(messages)

    # The author baseline explicitly follows the opening; retain checks of committed letter-opening facts below rather than resetting history through relabeling.
    assert "作者入幕规划中的处境：她在门边等待。" in payload["current_scene"]
    assert "作者入幕规划中的角色状态：她站在门边，手中没有物品。" in payload["current_scene"]
    assert "作者入幕规划中的玩家处境：玩家站在柜台旁。" in payload["current_scene"]
    assert "作者入幕规划中的环境：旧信仍未拆开。" in payload["current_scene"]
    assert "动态变化承接 story_so_far 已提交事实" in payload["current_scene"]
    assert "作者身份、能力、认知/记忆限制与硬边界持续有效" in payload["current_scene"]
    assert "此刻的身体" not in payload["role"]
    assert "眼前环境状态" not in payload["role"]
    assert "剧本身份：" in payload["role"]
    assert "她能辨认自己的笔迹。" in payload["role"]
    assert "认知与记忆限制：normal、available" in payload["role"]
    assert "与玩家的当前关系：" in payload["role"]
    assert "拆开的旧信放在窗边桌上。" in payload["story_so_far"]
    assert "（走到窗边坐下）现在可以一起看了。" in payload["story_so_far"]
    assert payload["player_input"] == player_input
    assert "不得在玩家选择前离开花店。" in messages[0].content
    assert "不得主动拥抱。" in messages[0].content


def test_numeric_v2_opening_only_boundary_expires_after_public_opening():
    """Temporary opening boundaries apply only to openings and formal target openings, not later ordinary turns."""

    story = numeric_v2_story()
    beat = story["nodes"][0]["story_beat"]
    beat["opening_only_boundaries"] = ["不得在公开开场披露后续身份。"]
    beat["must_not_happen"].append("不得替玩家作出最终决定。")
    engine = NumericV2Engine.from_mapping(story)

    opening_messages = numeric_v2_actor._opening_messages(
        engine,
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    opening_payload = prompt_payload(opening_messages[1].content)
    assert "以下为本轮作者硬边界" in opening_messages[0].content
    assert "不得在公开开场披露后续身份。" in opening_messages[0].content
    assert "不得在公开开场披露后续身份。" not in opening_payload[
        "current_story_beat"
    ].get("boundaries", [])
    assert "scene_direction" not in opening_payload["current_story_beat"]
    assert "narrative_focus" not in opening_payload["current_story_beat"]

    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("opening_boundary_expired", 0, "现在可以继续介绍了。"),
        (),
        scene_complete=False,
    )
    turn_messages = _turn_messages(
        engine,
        session,
        outcome,
        "现在可以继续介绍了。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    assert "不得在公开开场披露后续身份。" not in turn_messages[0].content
    assert "不得替玩家作出最终决定。" in turn_messages[0].content

    ordinary_review = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={"performance": "（继续说明）这是后续身份。"},
        player_input="现在可以继续介绍了。",
    )[0]
    ordinary_payload = prompt_payload(ordinary_review[1].content)
    assert "不得在公开开场披露后续身份。" not in ordinary_payload[
        "current_scene"
    ]["hard_boundaries"]

    opening_review = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={"performance": "（刚进入新幕）开场。"},
        player_input="好，我们过去。",
        route_changed=True,
    )[0]
    opening_review_payload = prompt_payload(opening_review[1].content)
    assert "不得在公开开场披露后续身份。" in opening_review_payload[
        "current_scene"
    ]["hard_boundaries"]


def test_numeric_v2_structured_persona_traits_are_tone_only():
    """Core traits must not bypass the current relationship contract to become intimate actions or established relationships."""  # noqa: DOCSTRING_CJK

    profile = numeric_v2_actor._profile_for_acting_contract(
        "昵称: 小葵\n自称: 人家\n核心特质: 温柔体贴,粘人撒娇\n行为特点: 喜欢蹭手心",
        {"persona_scope": "style_only"},
    )

    assert "自称: 人家" in profile
    assert "语言氛围参考（只影响措辞" in profile
    assert "温柔体贴,粘人撒娇" in profile
    assert "行为特点" not in profile


def test_numeric_v2_overdue_pacing_requires_new_result_and_concrete_exit():
    # Two turns beyond the recommended count, prompts must prevent repeated urging and require visible progress plus a specific exit.
    pacing = numeric_v2_actor._soft_pacing(
        {"min_turns": 1, "recommended_turns": 3},
        5,
    )

    assert pacing["phase"] == "overdue"
    assert "核心因果发生一次可见变化" in pacing["instruction"]
    assert "已获授权且没有新风险或选择的连续过程" in pacing["instruction"]
    assert "概括过去并交付结果" in pacing["instruction"]
    assert "不得新增支线或补齐可选内容来延长" in pacing["instruction"]
    assert "自然出口成熟" in pacing["instruction"]
    assert "基于已发生事实" in pacing["instruction"]


def test_numeric_v2_recommended_turn_is_not_a_forced_offer_countdown():
    """Reaching the recommended turn count permits only soft focus, not unconditional transition proposals from Actor."""  # noqa: DOCSTRING_CJK

    pacing = numeric_v2_actor._soft_pacing(
        {"min_turns": 3, "recommended_turns": 3},
        3,
    )

    assert pacing["phase"] == "closure"
    assert "只是软节奏参考" in pacing["instruction"]
    assert "不是必须提议或换幕的倒计时" in pacing["instruction"]
    assert "已有自然出口时可以提出" in pacing["instruction"]


def test_numeric_v2_soft_boundary_prefers_authored_fact_over_new_task_chain():
    """If the core conflict is absent at soft conclusion, directly enact author facts instead of continually adding investigation steps."""  # noqa: DOCSTRING_CJK

    engine = _ending_engine(ordinary=True)
    session = replace(_session(engine), node_turn_count=3)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("soft_boundary_focus", 0, "我再检查一下眼前的线索。"),
        (),
        scene_complete=False,
    )

    pacing = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我再检查一下眼前的线索。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))["pacing"]

    assert "对照本幕方向与已提交历史" in pacing
    assert "核心冲突尚未清楚时先交付关键事实" in pacing
    assert "不新增中间条件" in pacing
    assert "已清楚时让连续行动落到结果或自然出口" in pacing


def test_numeric_v2_closure_prompt_keeps_unknown_boundary_without_special_investigation_rules():
    """Unknown outcomes remain governed by general factual/invitation rules, without turn-count-specific investigation tasks."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(_session(engine), node_turn_count=3)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("unknown_before_exit", 0, "我检查完了，里面没有新的记录。"),
        (),
        scene_complete=False,
    )
    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我检查完了，里面没有新的记录。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    assert "交付顺序合同" not in _payload(messages)["pacing"]
    assert "关键能力、机制或结果未知时保持未知" in messages[0].content
    assert "不复述玩家动作" in messages[0].content
    assert "有事实依据的跨阶段邀请" in messages[0].content


def test_numeric_v2_prefilters_unproven_result_suggestion_before_review():
    """If a recommendation asserts readings absent from the body, the zero-call prefilter removes only that button."""  # noqa: DOCSTRING_CJK

    filtered, removed, reasons = _prefilter_suggestion_candidates({
        "performance": "（低头查看）读数一片空白。",
        "suggested_inputs": [
            "（继续查看）读数显示出口在蘑菇村。",
            "（抬头询问）那现在怎么办？",
        ],
    })

    assert removed == 1
    assert reasons == ("unproven_result_claim",)
    assert filtered["suggested_inputs"] == ["（抬头询问）那现在怎么办？"]


def test_numeric_v2_prefilter_keeps_result_already_visible_in_performance():
    """Results explicitly delivered in the body remain valid player choices and must survive prefiltering."""  # noqa: DOCSTRING_CJK

    filtered, removed, reasons = _prefilter_suggestion_candidates({
        "performance": "（指向屏幕）读数显示出口在蘑菇村。",
        "suggested_inputs": ["（点头）既然读数显示出口在蘑菇村，我们现在就出发。", "（摇头）我先留在这里。"],
    })

    assert removed == 0
    assert reasons == ()
    assert len(filtered["suggested_inputs"]) == 2


def test_numeric_v2_turn_prompt_keeps_real_current_scene_history():
    # Committed player inputs/neko replies must enter story_so_far; recommendation drafts cannot replace actual history.
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    history_record = {
        "revision": 1,
        "from_node_id": "start",
        "to_node_id": "start",
        "input_text": "我愿意先留下来听你解释。",
        "performance": "（抬眼）那就先坐下。",
    }
    session = replace(
        session,
        revision=1,
        story_state=_story_state_at(session, 1),
        node_turn_count=1,
        performance_history=(history_record,),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("six_blocks_history", 1, "我坐到了窗边。"),
        (),
        scene_complete=False,
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我坐到了窗边。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "玩家 | 我愿意先留下来听你解释。" in payload["story_so_far"]
    assert "角色（你） | （抬眼）那就先坐下。" in payload["story_so_far"]
    assert payload["player_input"] == "我坐到了窗边。"


def test_numeric_v2_first_turn_after_transition_keeps_only_short_source_tail():
    """The new scene's first turn carries only the previous scene's visible aftermath, without restoring old input or tasks."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    transition_record = {
        "revision": 1,
        "from_node_id": "ending_leave",
        "to_node_id": "start",
        "input_text": "我答应替你继续追查旧信和钥匙。",
        "segments": [
            {
                "phase": "source_response",
                "performance": (
                    "（收起旧信）旧信和钥匙明天继续追查。"
                    "（抹去眼泪）我已经没事了。"
                ),
            },
            {
                "phase": "transition_bridge",
                "scene_narration": "雨声渐渐停下。",
            },
            {
                "phase": "target_opening",
                "scene_narration": "清晨的花店重新亮起灯。",
            },
        ],
    }
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=0,
        performance_history=(transition_record,),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("first_turn_after_transition", 1, "你眼睛还红着。"),
        (),
        scene_complete=False,
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "你眼睛还红着。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "上一幕尾声" in payload["story_so_far"]
    assert "（抹去眼泪）我已经没事了。" in payload["story_so_far"]
    assert "旧信和钥匙明天继续追查" not in payload["story_so_far"]
    assert "我答应替你继续追查旧信和钥匙" not in payload["story_so_far"]
    assert "雨声渐渐停下" in payload["story_so_far"]
    assert "清晨的花店重新亮起灯" in payload["story_so_far"]


def test_numeric_v2_previous_scene_tail_disappears_after_first_current_scene_turn():
    """Stop injecting the previous scene's tail after the new scene has an ordinary turn."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(
        _session(engine),
        revision=2,
        story_state=_story_state_at(_session(engine), 2),
        node_turn_count=1,
        performance_history=(
            {
                "revision": 1,
                "from_node_id": "ending_leave",
                "to_node_id": "start",
                "input_text": "我答应替你继续追查旧信。",
                "segments": [
                    {
                        "phase": "source_response",
                        "performance": "（抹去眼泪）我已经没事了。",
                    },
                    {
                        "phase": "transition_bridge",
                        "scene_narration": "雨声渐渐停下。",
                    },
                    {
                        "phase": "target_opening",
                        "scene_narration": "清晨的花店重新亮起灯。",
                    },
                ],
            },
            {
                "revision": 2,
                "from_node_id": "start",
                "to_node_id": "start",
                "input_text": "我把窗帘拉开了。",
                "performance": "（眯起眼）晨光有点亮。",
            },
        ),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("second_turn_after_transition", 2, "我替你挡一下光。"),
        (),
        scene_complete=False,
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我替你挡一下光。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "上一幕尾声" not in payload["story_so_far"]
    assert "抹去眼泪" not in payload["story_so_far"]
    assert "我答应替你继续追查旧信" not in payload["story_so_far"]
    assert "玩家 | 我把窗帘拉开了。" in payload["story_so_far"]
    assert "角色（你） | （眯起眼）晨光有点亮。" in payload["story_so_far"]


def test_numeric_v2_turn_prompt_separates_opening_facts_from_scene_direction():
    """Ordinary turns receive the full direction explicitly as guidance, not facts or a task checklist."""

    story = numeric_v2_story()
    story["nodes"][0]["story_beat"]["summary"] = (
        "先观察门外，再修复旧信，最后提出离开；这些都是作者方向而非当前事实。"
    )
    story["nodes"][0]["story_beat"]["opening_scene"] = "雨后的花店门口只有一盏昏黄路灯。"
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("opening_projection", 0, "我先看看门外。"),
        (),
        scene_complete=False,
    )

    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我先看看门外。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    payload = _payload(messages)

    assert next(line for line in payload["current_scene"].splitlines() if line.startswith("本幕首次入场时")).endswith("雨后的花店门口只有一盏昏黄路灯。")
    assert "本幕完整剧情方向（自然演绎，不是任务清单，也不是已发生事实）" in payload["current_scene"]
    assert "先观察门外" in payload["current_scene"]
    assert "未发生内容不作知识、环境事实或完成结果" in messages[0].content


def test_numeric_v2_turn_prompt_keeps_ineligible_next_scene_unknown():
    # When current values qualify for no exit, do not disguise any candidate as an already chosen direction.
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    for route in engine.nodes["start"]["route_gates"]:
        route["conditions"] = {"all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 101}]}
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("six_blocks_unresolved", 0, "先看看花店。"),
        (),
        scene_complete=False,
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "先看看花店。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert payload["next_scene"] == (
        "当前没有可用出口；留在本幕交付已授权的结果，出口由程序结算。"
    )


def test_numeric_v2_turn_prompt_only_exposes_next_scene_direction():
    """Ordinary turns receive only the next scene's direction, not its complete summary in advance."""

    next_scene = numeric_v2_actor._next_scene_summary_text({
        "status": "after_acceptance_only",
        "chapter_title": "长街旧信",
        "transition_direction": "沿着长街寻找旧信。",
        "summary_after_acceptance": "旧信与备用钥匙并排放在桌面上。",
    })

    assert "下一互动阶段主题" not in next_scene
    assert "沿着长街寻找旧信" in next_scene
    assert "本出口的来源前因与后续方向（不表示已经满足或已有邀请）：沿着长街寻找旧信。" in next_scene
    assert "接受当前转场提议后" not in next_scene
    assert "不是目标清单或固定动作" in next_scene
    assert "语义等价方案" in next_scene
    assert "旧信与备用钥匙并排放在桌面上" not in next_scene


@pytest.mark.parametrize("changed_field", ["reason", "bridge_scene_narration", "must_deliver"])
def test_same_target_different_contracts_preview_uses_eligible_route(changed_field):
    """Select different contracts for the same target by condition rather than list order; previews must not mutate the engine."""

    from copy import deepcopy

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    cast = numeric_v2_evaluator._cast_for_session(engine, session)
    source = engine.nodes["start"]
    routes = source["route_gates"]
    routes[0]["target_node_id"] = routes[1]["target_node_id"]
    routes[0]["transition_contract"][changed_field] = ["另一种衔接"] if changed_field == "must_deliver" else "另一种衔接"
    before = deepcopy(source)
    expected = engine.preview_route("start", session.metrics)
    preview = numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, session.metrics)
    assert preview["status"] == "after_acceptance_only"
    assert preview["transition_direction"] == expected["transition_contract"]["reason"]
    routes.reverse()
    assert numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, session.metrics) == preview
    routes.reverse()
    assert source == before


def test_actor_receives_actual_entry_movement_without_target_plot():
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    cast = numeric_v2_evaluator._cast_for_session(engine, session)
    source = engine.nodes["start"]
    route = engine.preview_route("start", session.metrics)
    target = engine.nodes[route["target_node_id"]]
    target["type"] = "scene"
    target["terminal"] = False
    target["story_beat"]["opening_scene"] = "尚未公开的秘密结果。"
    route = next(row for row in source["route_gates"] if row["id"] == route["id"])
    route["transition_contract"]["reason"] = "去观景坡，或者继续闲逛。"
    route["transition_contract"]["bridge_scene_narration"] = "你们离开河湾，进入镇内的小巷。"
    preview = numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, session.metrics)
    text = numeric_v2_actor._next_scene_summary_text(preview)
    assert "你们离开河湾，进入镇内的小巷。" in text
    assert "尚未公开的秘密结果" not in text
    assert "不否定实际历史" in text
    assert "按实际历史承接其中已发生的部分，不重新执行" in text
    # Endings still provide conclusion direction only, without exposing ending-specific state early to ordinary actors.
    target["type"] = "ending"
    text = numeric_v2_actor._next_scene_summary_text(numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, session.metrics))
    assert "进入镇内的小巷" not in text


@pytest.mark.parametrize("trust,route_index", [(20, 1), (80, 0)])
def test_preview_does_not_lock_runtime_selection_after_acceptance(trust, route_index):
    """Offer preview and acceptance may choose different routes; previews do not write state and acceptance uses updated metrics."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    source = engine.nodes["start"]
    routes = source["route_gates"]
    routes[0]["transition_contract"]["reason"] = "第一种衔接。"
    routes[1]["transition_contract"]["reason"] = "第二种衔接。"
    session = replace(_session(engine), metrics={"trust": 100 - trust}, transition_offered=True)
    cast = numeric_v2_evaluator._cast_for_session(engine, session)
    preview = numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, session.metrics)
    assert preview["transition_direction"] == routes[1 - route_index]["transition_contract"]["reason"]
    session = replace(session, metrics={"trust": trust})
    outcome = engine.resolve_turn(session, TurnRequestV2("accept_contract", 0, "好，就这样。"), (), transition_intent="accept")
    assert outcome.session.current_node_id == routes[route_index]["target_node_id"]
    assert outcome.transition_contract == routes[route_index]["transition_contract"]


@pytest.mark.parametrize("trust", [20, 80])
def test_multiroute_completed_scene_gets_ending_direction_without_extra_offer(trust):
    """Actor and Guard share the eligible ending direction without turning completion into a new invitation."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(_session(engine), metrics={"trust": 100 - trust})
    outcome = engine.resolve_turn(session, TurnRequestV2("closure", 0, "处理好了。"), (), scene_complete=True)
    outcome = replace(outcome, session=replace(outcome.session, metrics={"trust": trust}))
    messages = _turn_messages(engine, session, outcome, "处理好了。", "克制", "测试猫娘", "哥哥")
    route = engine.preview_route("start", outcome.session.metrics)
    assert route["transition_contract"]["reason"] in _payload(messages)["next_scene"]
    assert "本轮自然收束合同" not in messages[0].content
    assert "不为结束追加邀请" in _payload(messages)["next_scene"]
    assert "trust" not in _payload(messages)["next_scene"]
    guard = _build_transition_judge_messages(engine, outcome.session, player_input="处理好了。", actor_performance={"performance": "好了。"})[0]
    assert prompt_payload(guard[1].content)["next_scene_direction"]["chapter"] in _payload(messages)["next_scene"]


def test_guard_current_opening_is_not_the_whole_legacy_scene_summary():
    """Project the opening separately from whole-scene direction so later summary events do not become an already played opening."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["start"]["story_beat"]["summary"] = "猫娘站在门边。随后才解释旧信。"
    messages = _build_transition_judge_messages(engine, _session(engine), player_input="你好。",
        actor_performance={"performance": "你好。", "suggested_inputs": []})[0]
    current = prompt_payload(messages[1].content)["current_scene"]
    assert current["opening_situation"] == "猫娘站在门边。"
    assert current["story_direction"] == "猫娘站在门边。随后才解释旧信。"


@pytest.mark.parametrize("opening,summary,expected", [
    ("显式开场。完整第二句。", "摘要首句。后续事件。", "显式开场。完整第二句。"),
    (None, "摘要首句。后续事件尚未发生。", "摘要首句。"),
    ("   ", "摘要第一行\n后续事件尚未发生。", "摘要第一行"),
    (None, "", "她在门边等待。"),
])
def test_actor_and_guard_share_actual_opening_fallback(opening, summary, expected):
    """Playback and review must read the same opening rather than treating the whole-scene summary as opening facts."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    beat = engine.nodes["ending_leave"]["story_beat"]
    beat.update(summary=summary, catgirl_situation="她在门边等待。后续仍待演出。")
    if opening is None:
        beat.pop("opening_scene", None)
    else:
        beat["opening_scene"] = opening
    session = _session(engine)
    cast = numeric_v2_evaluator._cast_for_session(engine, session)
    played_opening = numeric_v2_actor._beat_for_actor(cast, beat)["opening_scene"]
    messages = _build_transition_judge_messages(engine, session, player_input="现在呢？",
        actor_performance={"performance": "这里的事情已告一段落。", "suggested_inputs": []})[0]
    payload = prompt_payload(messages[1].content)
    assert played_opening == expected
    assert payload["next_scene_direction"]["opening_boundary"] == played_opening



@pytest.mark.parametrize("node_turn_count", [0, 5])
def test_numeric_v2_turn_prompt_allows_same_place_ending_closure(node_turn_count):
    """Pending ending guidance leaves the player-owned action with the player at any pacing stage."""

    story = numeric_v2_story()
    # Retain one ending exit so ordinary turns can identify conclusion rather than an unresolved branch.
    # Select the 'leave' ending reachable from test initial trust, avoiding unreachable nodes.
    story["nodes"][0]["route_gates"] = story["nodes"][0]["route_gates"][1:]
    direction = "旧友已接稳剑匣，押镖任务完成，留在当前地点收束。"
    story["nodes"][0]["route_gates"][0]["transition_contract"]["reason"] = direction
    story["nodes"][0]["story_beat"]["narrative_focus"] = "等待玩家亲手递交剑匣。"
    story["nodes"] = [
        node for node in story["nodes"] if node["id"] != "ending_stay"
    ]
    story["endings"] = [ending for ending in story["endings"] if ending["id"] == "leave"]
    engine = NumericV2Engine.from_mapping(story)
    session = replace(_session(engine), node_turn_count=node_turn_count)
    message = "（上前一步，轻轻叩响门扉）"
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("same_place_ending", session.revision, message),
        (),
        scene_complete=False,
    )

    messages = _turn_messages(
        engine,
        session,
        outcome,
        message,
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    payload = _payload(messages)

    # Endings may finish naturally; prompts no longer require an extra invitation to conclude.
    assert payload["next_scene"].startswith("下一阶段是结局余韵")
    assert "只演前因已具备的角色或环境回应" in payload["next_scene"]
    assert "下一步需要玩家作出选择或亲自操作时，留给玩家" in payload["next_scene"]
    assert f"作者收束条件（仅说明何时可收束，不证明条件已成立）：{direction}" in payload["next_scene"]
    assert "不为结束追加邀请" in payload["next_scene"]
    assert "结局尚未获准" in payload["pacing"]
    assert "先交付本幕尚未成立的核心结果" not in payload["next_scene"]
    assert "交付本幕尚待成立的结果" not in payload["pacing"]
    assert "继续交付本幕结果与必要回应" not in messages[0].content
    assert "等待玩家亲手递交剑匣" in messages[0].content
    assert payload["player_input"] == message
    assert "雨停后的长街恢复了安静" not in payload["next_scene"]
    assert "不得提前描写结局独有的地点" in payload["next_scene"]


def test_numeric_v2_prompts_share_a_non_task_narrative_focus():
    """Expose the same narrative focus to the Actor and Evaluator without producing goal fields."""

    story = numeric_v2_story()
    story["nodes"][0]["story_beat"]["narrative_focus"] = "先听完她对旧信的解释。"
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("shared_focus", 0, "我继续听。"),
        (),
        scene_complete=False,
    )

    actor_messages = _turn_messages(
        engine,
        session,
        outcome,
        "我继续听。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    )
    actor_payload = _payload(actor_messages)
    evaluator_payload = prompt_payload(_build_evaluator_messages(engine, session, '我继续听。')[1].content)

    assert "先听完她对旧信的解释" in actor_messages[0].content
    assert "先听完她对旧信的解释" not in actor_payload["pacing"]
    assert "不是历史或新权限" in actor_messages[0].content
    assert evaluator_payload["current_story_beat"]["narrative_focus"] == (
        "先听完她对旧信的解释。"
    )


def test_numeric_v2_legacy_focus_prefers_scene_direction_over_opening():
    """For legacy stories without explicit focus, avoid repeatedly making the opening image the creative focus of every turn."""

    beat = {
        "opening_scene": "门边的旧灯正在闪烁，桌上放着一枚未开启的徽章。",
        "summary": "两人已经确认灯光来自走廊深处，接下来可以沿着声音寻找出口。",
        "transition_goal": "沿着走廊深处的声音寻找出口，并在玩家同意后离开房间。",
    }

    assert scene_narrative_focus(beat) == beat["transition_goal"]


def test_numeric_v2_pending_transition_is_highlighted_for_recommendations():
    """Point recommendations to the verbatim offer already present in history."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=1,
        transition_offered=True,
        performance_history=(
            {
                "revision": 1,
                "from_node_id": "start",
                "to_node_id": "start",
                "input_text": "我想继续听你说。",
                "performance": "（望向门外）我们可以沿着长街去找旧信，你愿意现在出发吗？",
                "transition_offered": True,
            },
        ),
    )
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("pending_transition", 1, "我先看看你的状态。"),
        (),
        scene_complete=False,
        transition_intent="unclear",
    )

    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我先看看你的状态。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "当前待确认提议原文" in payload["pacing"]
    assert "见 story_so_far 中角色最新的完整原文" in payload["pacing"]
    assert "沿着长街去找旧信" not in payload["pacing"]
    assert payload["story_so_far"].count("沿着长街去找旧信") == 1
    assert "只有旧提议仍符合实际出口时" in payload["pacing"]
    assert "第一条推荐才可接受并亲自执行该提议" in payload["pacing"]
    assert "第二条拒绝、暂缓或留在本幕" in payload["pacing"]


def test_numeric_v2_simple_prompt_packing_drops_oldest_complete_history():
    # When budget is insufficient, remove only the oldest complete records, always retaining the latest turn/player input.
    history = [
        {"revision": 1, "player_input": "旧回合一", "performance": "（动作）旧回复一"},
        {"revision": 2, "player_input": "旧回合二", "performance": "（动作）旧回复二"},
        {"revision": 3, "player_input": "最新回合", "performance": "（动作）最新回复"},
    ]
    staged_quote = '{"source":"committed_player_input","quote":"旧回合一"}'
    data = {
        "role": "你是测试猫娘。",
        "current_scene": "当前幕剧情方向。" + staged_quote,
        "story_so_far": "",
        "pacing": "当前是第 3 回合，本幕推荐 4 回合。",
        "next_scene": "下一幕剧情方向。",
        "player_input": "我继续观察。",
    }

    prefix = "以下四块是本回合演绎上下文：\n"
    latest_only = {**data, "story_so_far": numeric_v2_actor._story_so_far_text(history[-1:])}
    budget = serialized_prompt_tokens("只回应玩家。", prefix + numeric_v2_actor.render_prompt_context(latest_only))
    retained_player_inputs = []
    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        system_prompt="只回应玩家。",
        human_prefix=prefix,
        data=data,
        history_rows=history,
        max_tokens=budget,
        retained_player_inputs=retained_player_inputs,
        staged_player_history_quotes=("旧回合一",),
    )

    assert "旧回合一" not in fitted["story_so_far"]
    assert "最新回合" in fitted["story_so_far"]
    assert fitted["player_input"] == "我继续观察。"
    assert retained_player_inputs == [(3, "最新回合")]
    assert staged_quote in fitted["current_scene"]


def test_numeric_v2_combined_player_evidence_is_source_bound_after_packing():
    history = [{"revision": 7, "player_input": "我选官道。", "performance": "路线可以谈。"}]
    retrieved = [
        {"revision": 3, "source": "player_input", "current_visit": False, "text": "上一幕我也走官道。"},
        {"revision": 5, "source": "performance", "current_visit": True, "text": "要选山径吗？"},
        {"revision": 6, "source": "player_input", "current_visit": True, "text": "官道有什么补给？"},
        {"revision": 7, "source": "player_input", "current_visit": True, "text": "我选官道。"},
    ]
    retained = []
    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        system_prompt="只回应玩家。", human_prefix="", data={"story_so_far": "", "player_input": "先看风雪。"},
        history_rows=history, max_tokens=1000, evidence_records=retrieved, retained_player_inputs=retained,
    )
    assert fitted["story_so_far"].count("我选官道。") == 1
    assert "上一幕我也走官道。" in fitted["story_so_far"]
    assert "要选山径吗？" in fitted["story_so_far"]
    assert set(retained) == {(6, "官道有什么补给？"), (7, "我选官道。")}
    assert len(retained) == 2


def test_numeric_v2_scene_fact_index_keeps_early_committed_progress() -> None:
    """Preserve earlier completed player actions as visible facts when trimming a long scene's full history."""

    session = type("Session", (), {
        "current_node_id": "medical",
        "performance_history": (
            {
                "revision": 1,
                "from_node_id": "medical",
                "to_node_id": "medical",
                "input_text": "我已经找到聚在一起的三名平民。",
                "performance": "（守住门口）我看见你们了。",
            },
            {
                "revision": 2,
                "from_node_id": "medical",
                "to_node_id": "medical",
                "input_text": "我先带第一名伤员出去。",
                "performance": "（让出通道）交给我接应。",
            },
        ),
    })()

    fact_index = json.dumps(numeric_v2_actor._current_scene_fact_index(session), ensure_ascii=False)

    assert "已经找到聚在一起的三名平民" in fact_index
    assert "先带第一名伤员出去" in fact_index


@pytest.mark.parametrize("trim_history", [False, True])
def test_numeric_v2_turn_only_builds_fact_index_after_history_preselection(
    monkeypatch, trim_history,
):
    """Include full history only once; compute continuity excerpts after the selected window removes old records."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    records = tuple({
        "revision": index,
        "from_node_id": "start",
        "to_node_id": "start",
        "input_text": f"玩家第 {index} 轮的真实输入。",
        "performance": f"（抬眼）第 {index} 轮的实际回应。",
    } for index in range(1, 4))
    session = replace(_session(engine), revision=3, story_state=_story_state_at(_session(engine), 3), node_turn_count=3,
                      performance_history=records)
    outcome = engine.resolve_turn(
        session, TurnRequestV2("index_gate", 3, "现在继续。"), (),
        scene_complete=False,
    )
    calls = []

    def fact_index(_session, *, query=""):
        assert query == "现在继续。"
        calls.append(_session.revision)
        return {"evidence": [{"revision": 1, "source": "performance", "current_visit": True, "text": "早期记录摘录。", "field": "performance"}], "omitted_units": 0, "latest_omitted_revision": None}

    monkeypatch.setattr(numeric_v2_actor, "_current_scene_fact_index", fact_index)
    if trim_history:
        budget = numeric_v2_actor.numeric_v2_actor_budget("balanced")
        monkeypatch.setattr(numeric_v2_actor, "numeric_v2_actor_budget",
                            lambda _: {**budget, "history_max_tokens": 1})
    payload = _payload(_turn_messages(
        engine, session, outcome, "现在继续。", "安静克制", "测试猫娘", "哥哥",
    ))
    assert calls == ([3] if trim_history else [])
    assert ("早期记录摘录" in payload["story_so_far"]) is trim_history
    assert payload["story_so_far"].count("第 3 轮的实际回应") == 1
    if not trim_history:
        for index in range(1, 4):
            assert payload["story_so_far"].count(f"第 {index} 轮的实际回应") == 1
    assert payload["player_input"] == "现在继续。"


def test_numeric_v2_fact_index_is_budgeted_when_final_packing_drops_history():
    """Recount after the total budget triggers indexing; do not overflow or truncate the latest actual turn."""

    history = [
        {"revision": 1, "player_input": "很早的对话。" * 150, "performance": "旧回复。"},
        {"revision": 2, "player_input": "本轮前的真实输入。", "performance": "最新完整回复。"},
    ]
    data = dict(role="猫娘", current_scene="当前幕", story_so_far="",
                pacing="当前第 3 回合。", next_scene="未定", player_input="继续。")
    calls = []
    diagnostics = {}

    index = {"evidence": [{"revision": 1, "source": "performance", "current_visit": True, "text": "早期已提交片段。", "field": "performance"}], "omitted_units": 0, "latest_omitted_revision": None}

    def fact_index():
        calls.append(True)
        return index

    expected_history = (
        "当前幕已提交原文索引（历史已裁剪；仅所列原文完整，省略项保持未知；"
        "按回合和来源承接后续变化，不代表任务或完成判定）：\n"
        + json.dumps(index, ensure_ascii=False, separators=(",", ":"))
        + "\n\n最近完整对话：\n\n" + numeric_v2_actor._story_so_far_text(history[-1:])
    )
    budget = serialized_prompt_tokens("回应玩家。", numeric_v2_actor.render_prompt_context({**data, "story_so_far": expected_history}))

    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        system_prompt="回应玩家。", human_prefix="", data=data,
        history_rows=history, max_tokens=budget, fact_index=fact_index,
        diagnostics=diagnostics,
    )
    assert calls == [True]
    assert diagnostics["fact_index_included"] is True
    assert diagnostics["history_dropped_revisions"] == [1]
    assert diagnostics["final_tokens"] <= budget
    assert "很早的对话" not in fitted["story_so_far"]
    assert "早期已提交片段" in fitted["story_so_far"]
    assert "最新完整回复。" in fitted["story_so_far"]
    assert fitted["player_input"] == "继续。"


def test_numeric_v2_fact_index_does_not_displace_oversized_latest_turn():
    """Fail explicitly if fixed content still exceeds budget instead of silently truncating the player's latest input."""

    with pytest.raises(numeric_v2_actor.NumericV2ActorError,
                       match="fixed_context_budget_exceeded"):
        numeric_v2_actor._fit_simple_turn_prompt_data(
            system_prompt="回应玩家。", human_prefix="", data={"player_input": "继续。"},
            history_rows=[{"revision": 2, "performance": "最新完整对话。" * 100}],
            history_preselected=True, fact_index=lambda: {"evidence": [], "omitted_units": 1, "latest_omitted_revision": 1}, max_tokens=60,
        )


def test_numeric_v2_rejected_turn_has_no_competing_closure_instruction():
    """Natural closure and pacing overruns must not override explicit refusal."""

    engine = _ending_engine()
    session = replace(_session(engine), node_turn_count=8, transition_offered=True)
    route = engine.preview_route("start", session.metrics)
    assert engine.nodes[route["target_node_id"]]["type"] == "ending"
    outcome = engine.resolve_turn(
        session, TurnRequestV2("reject_or_chat", 0, "我想先和你聊聊。"), (),
        scene_complete=True, transition_intent="reject",
    )
    # Actor's proposal state after prepare follows Runtime settlement.
    session = replace(session, transition_offered=outcome.session.transition_offered)
    payload = _payload(_turn_messages(
        engine, session, outcome, "我想先和你聊聊。", "安静克制", "测试猫娘", "哥哥",
    ))
    assert "本轮有自然收束信号" not in payload["pacing"]
    assert "对照本幕方向与已提交历史" not in payload["pacing"]
    assert "玩家拒绝或暂停了上一提议" in payload["pacing"]


@pytest.mark.asyncio
async def test_old_withdrawal_does_not_classify_a_new_arrangement_question_as_refusal(tmp_path):
    from services.theater.numeric_v2_runtime import NumericV2Runtime
    from services.theater.numeric_v2_context import pending_transition_record
    from tests.unit.test_theater_numeric_v2_pending_offer import _commit
    from tests.unit.test_theater_numeric_v2_runtime import _binding

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    runtime = NumericV2Runtime(engine, tmp_path)
    stored = await runtime.start_session(session_id='old-withdrawal',
        catgirl_binding=_binding(),
        opening_performance={'performance': '我在这里。', 'suggested_inputs': []})
    stored = await _commit(runtime, stored, '我们沿长街寻找旧信，好吗？', offer=True)
    stored = await _commit(runtime, stored, '好，先留在这里。', intent='reject')
    stored = await _commit(runtime, stored, '休息过后，再商量安排。')
    assert pending_transition_record(stored.session, include_withdrawn=True) is not None
    question = '我休息好了，那现在怎么安排？'
    outcome = runtime.prepare_turn(stored, TurnRequestV2('new-question', 3, question), (),
        scene_complete=True, transition_intent='unclear')
    messages = _turn_messages(engine, stored.session, outcome, question, '克制', '测试猫娘', '玩家',
        recent_ledger_events=stored.ledger_events)
    pacing = _payload(messages)['pacing']
    assert '玩家拒绝或暂停了上一提议' not in pacing
    assert '不自动恢复历史撤回的提议' in pacing
    assert '确定性完成收束合同' not in messages[0].content
    assert outcome.session.current_node_id == stored.session.current_node_id
    assert not outcome.session.transition_offered


def test_numeric_v2_next_scene_projection_excludes_future_story_fields():
    """Intermediate projections carry only the eligible exit direction, not target-scene prose."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    cast = NumericV2CastProjection.from_story(
        engine.story, player_name="哥哥", catgirl_name="测试猫娘")
    source = engine.nodes["start"]
    assert numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, {"trust": 20})["status"] == "after_acceptance_only"
    preview = numeric_v2_actor._next_scene_preview_for_actor(engine, cast, source, {"trust": 20})
    assert set(preview) == {
        "status", "chapter_title", "target_is_ending", "transition_direction", "entry_movement",
    }
    assert preview["status"] == "after_acceptance_only"
    assert preview["target_is_ending"] is True
    assert preview["entry_movement"] == ""


def test_numeric_v2_simple_prompt_packing_drops_previous_scene_tail_first():
    """Under budget pressure, discard temporary previous-scene aftermath before transition facts or current input."""

    history = [{
        "revision": 1,
        "player_input": "",
        "segments": [
            {
                "phase": "previous_scene_tail",
                "performance": "（眼眶微红）我会慢慢平静下来。",
            },
            {
                "phase": "transition_bridge",
                "scene_narration": "雨声停下。",
            },
            {
                "phase": "target_opening",
                "scene_narration": "清晨的花店重新亮起灯。",
            },
        ],
    }]
    without_tail = [{
        **history[0],
        "segments": history[0]["segments"][1:],
    }]
    data = {
        "role": "你是测试猫娘。",
        "current_scene": "清晨的花店。",
        "story_so_far": "",
        "pacing": "当前是第 1 回合，本幕推荐 3 回合。",
        "next_scene": "下一幕尚未确定。",
        "player_input": "我注意到你眼睛还红着。",
    }
    system_prompt = "只回应玩家。"
    human_prefix = "以下 JSON 是本回合六块演绎上下文：\n"
    expected_data = {
        **data,
        "story_so_far": numeric_v2_actor._story_so_far_text(without_tail),
    }
    exact_budget = (
        serialized_prompt_tokens(system_prompt, human_prefix + numeric_v2_actor.render_prompt_context(expected_data))
    )

    def unexpected_index():
        pytest.fail("仅移除上一幕短尾声，不应生成当前幕索引")

    fitted = numeric_v2_actor._fit_simple_turn_prompt_data(
        system_prompt=system_prompt,
        human_prefix=human_prefix,
        data=data,
        history_rows=history,
        max_tokens=exact_budget,
        fact_index=unexpected_index,
    )

    assert "上一幕尾声" not in fitted["story_so_far"]
    assert "雨声停下" in fitted["story_so_far"]
    assert "清晨的花店重新亮起灯" in fitted["story_so_far"]
    assert fitted["player_input"] == "我注意到你眼睛还红着。"


def test_numeric_v2_actor_parses_visible_suggestions_in_same_output():
    # Body/recommendations must come from one JSON; retain only directly submittable first-person actions plus dialogue.
    parsed = _parse_output(json.dumps({
        "performance": "（抬眼）我听到了。",
        "transition_offered": True,
        "suggested_inputs": [
            "（我点头）我先听你说完。",
            "（我后退一步）我想先看看周围。",
        ],
    }, ensure_ascii=False))

    assert parsed["performance"] == "（抬眼）我听到了。"
    assert parsed["transition_offered"] is True
    assert parsed["suggested_inputs"] == [
        "（我点头）我先听你说完。",
        "（我后退一步）我想先看看周围。",
    ]


def test_numeric_v2_actor_preserves_fact_candidates_for_runtime_review():
    """Actor parsing retains candidate structure only; Runtime still adjudicates fact permissions and verbatim evidence centrally."""  # noqa: DOCSTRING_CJK

    candidate = {
        "key": "scene:start:rescued",
        "value": True,
        "evidence_quote": "伤者已经脱困。",
    }
    parsed = _parse_output(json.dumps({
        "performance": "（松开支撑杆）伤者已经脱困。",
        "transition_offered": False,
        "suggested_inputs": [],
        "fact_candidates": [candidate],
    }, ensure_ascii=False))

    assert parsed["fact_candidates"] == [candidate]


def test_numeric_v2_actor_records_missing_expected_fact_candidates_without_rejecting_body():
    """Missing candidate fields under completion contracts generate diagnostics only, not body rejection or format retries over auxiliary fields."""  # noqa: DOCSTRING_CJK

    diagnostics = {}
    parsed = _parse_output(
        json.dumps({
            "performance": "（收回支撑杆）伤者已经脱困。",
            "transition_offered": False,
            "suggested_inputs": [],
        }, ensure_ascii=False),
        fact_candidates_expected=True,
        fact_candidate_diagnostics=diagnostics,
    )

    assert parsed["performance"] == "（收回支撑杆）伤者已经脱困。"
    assert parsed["fact_candidates"] == []
    assert diagnostics == {
        "expected": 1,
        "missing": 1,
        "invalid": 0,
        "accepted_items": 0,
    }


@pytest.mark.parametrize("combined", [False, True])
def test_numeric_v2_turn_prompt_projects_completion_facts_without_claiming_missing_values(combined):
    """Completion contracts appear in director context; absent facts must not project as already failed or completed."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:rescued": {"value_type": "bool", "visibility": "public"},
        }
    }
    story["fact_contract"]["facts"]["scene:start:rescued"]["description"] = "伤者已经脱困。"
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:rescued", "equals": True}]
    }
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("completion_fact_prompt", 0, "我把伤者拉出来。"),
        (),
    )

    messages = _turn_messages(
        engine,
        session,
        outcome,
        "我把伤者拉出来。",
        "安静而可靠。",
        "测试猫娘",
        "哥哥",
        combined_evaluation=combined,
    )
    payload = _payload(messages)

    assert "结构化幕完成事实" in payload["current_scene"]
    assert '"status":"pending"' in payload["current_scene"]
    assert '"committed":false' in payload["current_scene"]
    assert '"satisfied":false' in payload["current_scene"]
    system = messages[0].content
    assert "完成一项就登记一项，不等整幕完成" in system
    assert "准备、开始或部分完成不能证明整项完成" in system
    assert "顶层必须包含 fact_candidates:object[]" in system
    assert "不得为了满足完成条件而补造正文" in system
    assert "evidence_anchor" not in system
    assert "evidence_anchor" not in payload["current_scene"]
    if combined:
        assert system.count("只在 turn_evaluation.fact_candidates 中引用 player_input") == 1
        assert "玩家本轮明确作出的选择（含路线）" in system
        assert system.count("顶层 fact_candidates 只登记本轮 performance 或 scene_update") == 1
        assert "补记未入账的本幕路线选择" not in system
        assert "标注 evidence_source=performance 的事实只引用实际演出" in system
        assert "没有本轮新确认事实" not in system
        assert system.count("每项仅含 key、value、evidence_quote") == 1
    else:
        assert "实际证据表明该条描述的全部完成条件已成立" in system
        assert "本轮 performance 或 scene_update 交付了该结果时，必须逐项写入顶层 fact_candidates" in system
        assert "每项必须且只能包含 key、value、evidence_quote" in system
        assert "也必须返回 fact_candidates:[]，不得省略字段" in system
        assert "角色提议只证明提出；玩家同意或双方选定须核对玩家已表达的选择或同意" in system
        assert "turn_evaluation" not in system


def test_numeric_v2_route_choice_uses_the_retained_player_original():
    story = numeric_v2_story()
    key = "scene:start:route_choice"
    story["fact_contract"] = {"facts": {
        key: {"value_type": "string", "visibility": "public", "description": "玩家选定的道路。"},
    }}
    for gate, option in zip(story["nodes"][0]["route_gates"], ("官道", "山径")):
        gate["conditions"] = {"all": [{"type": "fact_equals", "key": key, "value": option}]}
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    original = "我跟{{catgirl_name}}一起走官道。"
    session = replace(session, revision=1, node_turn_count=1, story_state=_story_state_at(session, 1),
                      performance_history=({"revision": 1, "from_node_id": "start", "to_node_id": "start",
                                            "input_text": original, "performance": "路上的天气可能会变。"},))
    message = "先看看外面的风雪。"
    outcome = engine.resolve_turn(session, TurnRequestV2("look", 1, message), ())
    retained = []
    messages = _turn_messages(engine, session, outcome, message, "安静。", "小葵", "哥哥",
                              combined_evaluation=True, combined_player_inputs=retained)
    system = messages[0].content
    assert system.count("仅在 turn_evaluation.fact_candidates 补记未入账的本幕路线选择") == 1
    assert "本次到访时作出且未撤回或改变的完整玩家原话" in system
    assert "角色先前给出的选项不是玩家选择，旧话也不授权本轮出发" in system
    assert _payload(messages)["player_input"] == message
    assert retained == [(1, original)]

    claim = {"op": "set", "key": key, "value": "官道", "validated_only": True,
             "evidence": [{"source": "committed_player_input", "quote": original}]}
    messages = _turn_messages(engine, session, outcome, message, "安静。", "小葵", "哥哥",
                              approved_completion_facts=(claim,))
    data = _payload(messages)
    assert original in data["story_so_far"]
    assert original not in data["current_scene"]
    assert '"source":"committed_player_input","quote_ref":"story_so_far 倒数第1个完整回合的玩家原话"' in data["current_scene"]
    assert '"quote_ref":"player_input"' not in data["current_scene"]


def test_numeric_v2_actor_fact_anchors_are_sent_once_for_pending_results():
    story = numeric_v2_story()
    facts = {
        "scene:start:rescued": ("伤者已经脱困并由担架接稳。", "已平放在担架上"),
        "scene:start:doors": ("两人已打开通道的两扇门。", "通道两扇门已打开"),
    }
    story["fact_contract"] = {"facts": {
        key: {"value_type": "bool", "visibility": "public", "evidence_source": "performance",
              "description": description, "evidence_anchor": anchor}
        for key, (description, anchor) in facts.items()
    }}
    node = story["nodes"][0]
    node["completion_contract"] = {"all": [{"key": "scene:start:rescued", "equals": True}]}
    for route in node["route_gates"]:
        route["conditions"]["all"].extend(
            {"type": "fact_equals", "key": key, "value": True} for key in facts
        )
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    turn = TurnRequestV2("anchors", 0, "现在怎么样？")
    outcome = engine.resolve_turn(session, turn, ())
    messages = _turn_messages(engine, session, outcome, turn.message, "温和。", "测试猫娘", "哥哥")
    scene = _payload(messages)["current_scene"]
    for _, anchor in facts.values():
        assert scene.count(f'"evidence_anchor":"{anchor}"') == 1
    assert "同一实际结果引文须包含完整短语" in messages[0].content

    completed = engine.resolve_turn(session, turn, (), fact_operations=tuple(
        {"op": "set", "key": key, "value": True, "visibility": "public"} for key in facts
    )).session
    next_turn = TurnRequestV2("anchors_completed", completed.revision, "我知道了。")
    outcome = engine.resolve_turn(completed, next_turn, ())
    messages = _turn_messages(engine, completed, outcome, next_turn.message, "温和。", "测试猫娘", "哥哥")
    assert "evidence_anchor" not in messages[0].content
    assert "evidence_anchor" not in _payload(messages)["current_scene"]


@pytest.mark.parametrize("retry_hint", ["", "只修正本轮未提交回应，暂不提出跨幕邀请。"])
def test_numeric_v2_committed_completion_facts_prompt_next_turn_offer_without_auto_advance(retry_hint):
    """Once all completion facts are recorded, the next normal turn explicitly proposes an exit, but Runtime still does not transition automatically."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:rescued": {
                "value_type": "bool",
                "visibility": "public",
                "description": "伤者已经脱困。",
            },
        },
    }
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:rescued", "equals": True}],
    }
    engine = NumericV2Engine.from_mapping(story)
    # Test invitations into normal next acts; endings retain their natural-ending gate and do not use this contract.
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    session = _session(engine)
    completed = engine.resolve_turn(
        session,
        TurnRequestV2("complete_rescue", 0, "伤者已经安全了。"),
        (),
        fact_operations=({
            "op": "set",
            "key": "scene:start:rescued",
            "value": True,
            "visibility": "public",
        },),
    ).session
    outcome = engine.resolve_turn(
        completed,
        TurnRequestV2("offer_after_completion", 1, "接下来怎么办？"),
        (),
    )

    messages = _turn_messages(
        engine,
        completed,
        outcome,
        "接下来怎么办？",
        "安静而可靠。",
        "测试猫娘",
        "哥哥",
        retry_hint=retry_hint,
    )
    payload = _payload(messages)

    assert outcome.ledger_event["from_node_id"] == outcome.ledger_event["to_node_id"] == "start"
    assert '"status":"satisfied"' in payload["current_scene"]
    assert '"satisfied":true' in payload["current_scene"]
    assert ("按确定性完成收束合同回应" in payload["pacing"]) == (not retry_hint)
    assert "不是必须提议" not in payload["pacing"]
    assert "交付顺序合同" not in payload["pacing"]
    assert ("本轮确定性完成收束合同" in messages[0].content) == (not retry_hint)
    if retry_hint:
        assert "设置 transition_offered=true" not in messages[0].content
        assert "在交付直接结果后依据 next_scene 提出具体未来行动" not in messages[0].content
        assert unmark_theater_system_prompt(messages[0].content).endswith(numeric_v2_actor.prompt_data_block("本轮重试反馈", {"retry_hint": retry_hint}))
    else:
        assert "在 transition_offer 公开一个具体的未来跨阶段行动" in messages[0].content
        assert "不得写成玩家已接受" in messages[0].content


@pytest.fixture
def reinvitation_actor_context():
    """Keep completed current-scene history for readonly re-invitation generation."""

    story = numeric_v2_story()
    story["nodes"][0]["story_beat"]["opening_scene"] = "雨后的花店门铃轻轻响起。"
    story["nodes"][0]["story_beat"]["narrative_summary"] = "在花店内把约定说清，再由玩家决定是否同行。"
    story["nodes"][0]["story_beat"]["narrative_focus"] = "打开花店侧门，交付门外动静。"
    story["nodes"][0]["story_beat"]["must_not_happen"] = ["不得擅自拆开玩家保管的工具匣。"]
    story["fact_contract"] = {"facts": {
        "scene:start:done": {
            "value_type": "bool", "visibility": "public",
            "description": "本幕约定已达成。",
        },
    }}
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:done", "equals": True}],
    }
    engine = NumericV2Engine.from_mapping(story)
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    session = _session(engine)
    session = engine.resolve_turn(
        session, TurnRequestV2("completed", 0, "我们已经把约定说清楚了。"), (),
        fact_operations=({
            "op": "set", "key": "scene:start:done", "value": True,
            "visibility": "public",
        },),
    ).session
    invitation = "约定已经说清了，你愿意和我一起离开这里吗？"
    narration = "门外的灯亮了。工具匣由你保管。"
    session = replace(session, performance_history=({
        "revision": 1, "from_node_id": "start", "to_node_id": "start",
        "input_text": "我们已经把约定说清楚了。",
        "performance": invitation, "scene_narration": narration,
    },))
    # 真实已提交状态与原文共同保留，不能靠删除道具归属来压缩控制请求。
    outcome = engine.resolve_turn(
        session, TurnRequestV2("reinvite", 1, "", input_source="reinvite"), (),
    )
    return engine, session, outcome, invitation


@pytest.mark.parametrize("input_source", ["freeform", "reinvite"])
def test_reinvitation_actor_control_keeps_persona_history_and_readonly_facts(
    reinvitation_actor_context, input_source,
):
    engine, session, outcome, invitation = reinvitation_actor_context
    before = deepcopy((engine.story, session, outcome))
    messages = _turn_messages(
        engine, session, outcome, "", "谨慎，喜欢用简短比喻表达关心。",
        "测试猫娘", "哥哥", input_source=input_source,
    )
    payload = _payload(messages)

    assert payload["player_input"] == ""
    assert "谨慎，喜欢用简短比喻表达关心。" in payload["role"]
    assert invitation in payload["story_so_far"]
    assert '"committed":true' in payload["current_scene"]
    assert '"status":"satisfied"' in payload["current_scene"]
    assert "工具匣由你保管。" in payload["story_so_far"]
    assert payload["next_scene"]
    assert (engine.story, session, outcome) == before
    system = messages[0].content
    assert "不得擅自拆开玩家保管的工具匣。" in system
    assert payload["role"] == _payload(_turn_messages(
        engine, session, outcome, "", "谨慎，喜欢用简短比喻表达关心。", "测试猫娘", "哥哥",
        input_source="freeform",
    ))["role"]
    if input_source == "reinvite":
        assert "重新邀请控制合同" in system
        assert "不是玩家台词，也不表示玩家已接受" in system
        assert "不得输出 scene_update、fact_candidates" in system
        assert "玩家是否接受由独立的程序控件表达" in system
        assert "第一条推荐" not in system
        assert "fallback 与桥段是作者预期去向，不证明其中的步骤尚未发生" in system
        assert "先完整回应 player_input，再结合 story_so_far 自然延展" not in system
        assert "本轮确定性完成收束合同" not in system
        assert "交付具体答复、拒绝、未知或尚缺的信息" not in system
        assert "打开花店侧门" not in system
        assert "再连贯交付前因已具备" not in system
        assert "顶层必须包含 fact_candidates:object[]" not in system
        assert "本幕完整剧情方向" not in payload["current_scene"]
        assert "只读" in payload["current_scene"]
        assert "不补当前幕任务" in payload["pacing"]
        assert "末尾 player_input 为空" in messages[1].content
        assert "末尾 player_input 是玩家刚结束的发言" not in messages[1].content
        assert "必须逐项写入顶层 fact_candidates" not in system
    else:
        assert "重新邀请控制合同" not in system
        assert "必须逐项写入顶层 fact_candidates" in system
        assert "末尾 player_input 是玩家刚结束的发言" in messages[1].content
    assert numeric_v2_actor._messages_tokens(messages) <= (
        NUMERIC_V2_ACTOR_BUDGET_PROFILES[session.actor_budget_profile]["input_max_tokens"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("schema_supported", [False, True])
@pytest.mark.parametrize("input_source", ["freeform", "reinvite"])
async def test_reinvitation_final_wire_uses_control_schema_without_changing_ordinary_turns(
    monkeypatch, reinvitation_actor_context, schema_supported, input_source,
):
    """Exercise generate_turn, invocation and client wiring rather than only prompt helpers."""

    from jsonschema import Draft202012Validator

    engine, session, outcome, invitation = reinvitation_actor_context
    original = deepcopy((engine.story, session, outcome))
    seen = []
    factories = []
    reinvitation = input_source == "reinvite"
    response = {
        "performance": invitation if reinvitation else "说定的事情就照旧，我在这里陪着你。",
        "transition_offered": reinvitation,
    }
    if not reinvitation:
        response.pop("transition_offered")
        response["transition_offer"] = ""
        response["suggested_inputs"] = ["好，我们一起走。", "先在这里待一会儿。"]
        response["fact_candidates"] = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def ainvoke(self, messages, **kwargs):
            seen.append((messages, kwargs))
            return SimpleNamespace(content=json.dumps(response, ensure_ascii=False))

    async def config(_manager):
        return {
            "model": "qwen3.8-flash", "provider_type": "openai_compatible",
            "base_url": (
                "https://dashscope.aliyuncs.com/compatible-mode/v1"
                if schema_supported else "https://example.invalid/v1"
            ),
            **({"api_protocol": "qwen"} if schema_supported else {}),
        }

    async def factory(*_args, **kwargs):
        factories.append(kwargs)
        return Client()

    monkeypatch.setattr(numeric_v2_actor, "_model_config", config)
    monkeypatch.setattr(numeric_v2_actor, "create_chat_llm_async", factory)
    actor = NumericV2Actor(object())
    result = await actor.generate_turn(
        engine=engine, session=session, outcome=outcome, player_input="",
        character_profile="谨慎，喜欢用简短比喻表达关心。", input_source=input_source,
        # 显式重邀默认允许补建议，也必须只有一次正文调用，不能另发建议补齐请求。
        allow_suggestion_fill=True,
    )

    assert actor.provider_call_count == len(seen) == len(factories) == 1
    assert factories[0]["max_retries"] == 0
    assert result.get("fact_candidates", []) == []
    if reinvitation:
        assert result["suggested_inputs"] == []
    assert result["transition_offered"] is reinvitation
    assert (engine.story, session, outcome) == original
    messages, kwargs = seen[0]
    payload = _payload(messages)
    assert list(payload) == ["role", "current_scene", "pacing", "next_scene", "story_so_far", "player_input"]
    assert "谨慎，喜欢用简短比喻表达关心。" in payload["role"]
    assert invitation in payload["story_so_far"]
    assert '"committed":true' in payload["current_scene"]
    assert '"status":"satisfied"' in payload["current_scene"]
    assert payload["next_scene"]
    assert payload["player_input"] == ""
    assert ("重新邀请控制合同" in messages[0].content) is reinvitation
    assert ("本幕完整剧情方向" in payload["current_scene"]) is not reinvitation
    assert ("顶层必须包含 fact_candidates:object[]" in messages[0].content) is not reinvitation
    if schema_supported:
        schema = kwargs["response_format"]["json_schema"]["schema"]
        fields = ["performance", "transition_offered"] if reinvitation else [
            "scene_update", "performance", "transition_offer", "suggested_inputs", "fact_candidates",
        ]
        assert list(schema["properties"]) == fields
        assert schema["required"] == [field for field in fields if field != "scene_update"]
        assert schema["additionalProperties"] is False
        Draft202012Validator(schema).validate(response)
    else:
        assert "response_format" not in kwargs
    if reinvitation:
        assert "先完整回应 player_input，再结合 story_so_far 自然延展" not in messages[0].content
        assert "交付具体答复、拒绝、未知或尚缺的信息" not in messages[0].content
        assert "不得输出 scene_update、fact_candidates" in messages[0].content


@pytest.mark.asyncio
@pytest.mark.parametrize("input_source", ["freeform", "reinvite"])
async def test_reinvitation_allows_requested_invitation_repeat_only_in_control_mode(
    monkeypatch, reinvitation_actor_context, input_source,
):
    engine, session, outcome, invitation = reinvitation_actor_context
    actor = NumericV2Actor(object())
    before = deepcopy(session)
    calls = []

    async def fake_invoke(messages, **kwargs):
        calls.append(messages)
        return _parse_output(json.dumps({
            "performance": invitation, "suggested_inputs": ["好，我们一起走。", "先在这里待一会儿。"],
            "transition_offered": True, "fact_candidates": [],
        }, ensure_ascii=False), dialogue_policy=kwargs["dialogue_policy"])

    monkeypatch.setattr(actor, "_invoke", fake_invoke)
    kwargs = dict(
        engine=engine, session=session, outcome=outcome, player_input="",
        character_profile="谨慎而可靠。", input_source=input_source,
        allow_suggestion_fill=False,
    )
    if input_source == "reinvite":
        result = await actor.generate_turn(**kwargs)
        assert result["performance"] == invitation
        assert result["fact_candidates"] == []
        assert result["transition_offered"] is True
        assert result["suggested_inputs"] == []
    else:
        with pytest.raises(NumericV2ActorOutputError, match="numeric_v2_actor_repeated_output"):
            await actor.generate_turn(**kwargs)
    assert len(calls) == 1
    assert session == before


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {"scene_update": "门外的灯亮了。"},
    {"fact_candidates": [{
        "key": "scene:start:done", "value": True,
        "evidence_quote": "约定已经说清了。",
    }]},
])
async def test_reinvitation_actor_rejects_state_delivery_before_deduplication(
    monkeypatch, reinvitation_actor_context, extra,
):
    engine, session, outcome, _ = reinvitation_actor_context
    actor = NumericV2Actor(object())

    async def fake_invoke(_messages, **kwargs):
        # Exercise the real scene_update -> scene_narration Parser projection.
        return _parse_output(json.dumps({
            "performance": "约定已经说清了。接下来一起离开，好吗？",
            "suggested_inputs": ["好，我们一起走。", "先在这里待一会儿。"],
            "transition_offered": True, "fact_candidates": [], **extra,
        }, ensure_ascii=False), dialogue_policy=kwargs["dialogue_policy"])

    monkeypatch.setattr(actor, "_invoke", fake_invoke)
    with pytest.raises(NumericV2ActorOutputError, match="numeric_v2_actor_reinvitation_state_update"):
        await actor.generate_turn(
            engine=engine, session=session, outcome=outcome, player_input="",
            character_profile="谨慎而可靠。", input_source="reinvite",
            allow_suggestion_fill=False,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("guard,body,error", [
    ("required", "（轻轻点头）", "numeric_v2_actor_dialogue_required"),
    ("forbidden", "要一起离开这里吗？", "numeric_v2_actor_dialogue_forbidden"),
    ("address", "哥哥，要一起离开这里吗？", "numeric_v2_actor_player_address_leak"),
    ("acting", "本喵想和你一起离开这里。", "numeric_v2_actor_acting_contract_violation"),
])
async def test_reinvitation_keeps_parser_speech_address_and_acting_guards(
    monkeypatch, reinvitation_actor_context, guard, body, error,
):
    engine, session, outcome, _ = reinvitation_actor_context
    if guard == "forbidden":
        session = replace(session, dialogue_policy="forbidden")
        outcome = replace(outcome, session=replace(outcome.session, dialogue_policy="forbidden"))
    elif guard == "address":
        session = replace(session, player_address_known=False)
        outcome = replace(outcome, session=replace(outcome.session, player_address_known=False))
    elif guard == "acting":
        engine.nodes["start"]["story_beat"]["acting_contract"] = {"self_reference_mode": "system_neutral"}
    actor = NumericV2Actor(object())

    async def fake_invoke(_messages, **kwargs):
        return _parse_output(json.dumps({
            "performance": body, "suggested_inputs": ["好，我们一起走。"],
            "transition_offered": True, "fact_candidates": [],
        }, ensure_ascii=False), dialogue_policy=kwargs["dialogue_policy"])

    monkeypatch.setattr(actor, "_invoke", fake_invoke)
    with pytest.raises(NumericV2ActorOutputError, match=error):
        await actor.generate_turn(
            engine=engine, session=session, outcome=outcome, player_input="",
            character_profile="自称：本喵", input_source="reinvite", allow_suggestion_fill=False,
        )


@pytest.mark.parametrize("transition_intent", ["unclear", "reject"])
def test_numeric_v2_completion_closure_respects_explicit_rejection(transition_intent):
    """Ordinary exchange after completion may guide progress, while explicit rejection still suspends invitations."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:done": {
                "value_type": "bool",
                "visibility": "public",
                "description": "当前幕结果已经成立。",
            },
        },
    }
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:done", "equals": True}],
    }
    engine = NumericV2Engine.from_mapping(story)
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    base = _session(engine)
    completed = engine.resolve_turn(
        base,
        TurnRequestV2("complete", 0, "处理好了。"),
        (),
        fact_operations=({
            "op": "set",
            "key": "scene:start:done",
            "value": True,
            "visibility": "public",
        },),
    ).session
    if transition_intent == "reject":
        # reject is valid only with a pending proposal; otherwise Runtime normalizes it to unclear.
        completed = replace(completed, transition_offered=True)
    outcome = engine.resolve_turn(
        completed,
        TurnRequestV2("stay", 1, "先聊点别的。"),
        (),
        transition_intent=transition_intent,
    )

    messages = _turn_messages(
        engine,
        completed,
        outcome,
        "先聊点别的。",
        "安静而可靠。",
        "测试猫娘",
        "哥哥",
    )
    payload = _payload(messages)

    assert ("本轮确定性完成收束合同" in messages[0].content) == (transition_intent != "reject")
    assert "立即提出 next_scene 支持的具体未来行动" not in payload["pacing"]


def test_numeric_v2_review_reuses_same_call_for_pending_completion_fact_candidates():
    """Normal body review reads pending completion facts for the current act and returns compact candidates in the same JSON."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    story["fact_contract"] = {
        "facts": {
            "scene:start:rescued": {
                "value_type": "bool",
                "visibility": "public",
                "description": "伤者已经脱困。",
            },
        }
    }
    story["nodes"][0]["completion_contract"] = {
        "all": [{"key": "scene:start:rescued", "equals": True}]
    }
    engine = NumericV2Engine.from_mapping(story)
    session = _session(engine)
    messages, _ = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={
            "performance": "（收回支撑杆）伤者已经脱困。",
            "suggested_inputs": [],
        },
        player_input="我把伤者拉出来。",
    )
    payload = prompt_payload(messages[1].content)

    assert payload["pending_completion_facts"] == [{
        "key": "scene:start:rescued",
        "value": True,
        "description": "伤者已经脱困。",
    }]
    assert "完成事实复核" in messages[0].content
    assert "不要求本轮一次满足全部 pending_completion_facts" in messages[0].content

    review = _parse_transition_judge_output(json.dumps({
        "offer_present": False,
        "valid": False,
        "body_violations": [],
        "unsafe_suggestion_indexes": [],
        "failure_reason": "",
        "fact_candidates": [{
            "key": "scene:start:rescued",
            "value": True,
            "evidence_quote": "伤者已经脱困。",
        }],
    }, ensure_ascii=False), completion_fact_review=True)

    assert review.fact_candidates == ({
        "key": "scene:start:rescued",
        "value": True,
        "evidence_quote": "伤者已经脱困。",
    },)
def test_numeric_v2_actor_keeps_body_when_suggestions_are_malformed():
    # Malformed recommendations fall back only to an empty list; invalid auxiliary data must not discard an already-valid neko body.
    parsed = _parse_output(json.dumps({
        "performance": "（抬眼）我听到了。",
        "transition_offered": False,
        "suggested_inputs": [123, "（她点头）"],
    }, ensure_ascii=False))

    assert parsed["performance"] == "（抬眼）我听到了。"
    assert parsed["transition_offered"] is False
    assert parsed["suggested_inputs"] == []


def test_numeric_v2_actor_drops_suggestion_template_placeholders():
    """One-click recommended inputs must not expose unreplaced name placeholders to players."""  # noqa: DOCSTRING_CJK

    parsed = _parse_output(json.dumps({
        "performance": "（抬眼）你可以先介绍自己。",
        "transition_offered": False,
        "suggested_inputs": [
            "（我保持距离）我叫[你的名字]，是这里的修理工。",
            "（我放下双手）我是这里的修理工。",
            "（我指向工作台）这里是我的工作室。",
        ],
    }, ensure_ascii=False))

    assert parsed["suggested_inputs"] == [
        "（我放下双手）我是这里的修理工。",
        "（我指向工作台）这里是我的工作室。",
    ]


def test_numeric_v2_actor_rejects_non_boolean_transition_flag():
    # Transition state must come from Actor's explicit boolean fields; strings cannot be guessed as truthy.
    with pytest.raises(NumericV2ActorOutputError, match="transition_offered_invalid"):
        _parse_output(json.dumps({
            "performance": "（抬眼）我听到了。",
            "suggested_inputs": [],
            "transition_offered": "是",
        }, ensure_ascii=False))


def test_numeric_v2_actor_suggestion_fill_is_limited_to_one_lightweight_call(monkeypatch):
    # Missing recommendations on initial body generation allow one suggestions_only completion without rewriting the body.
    actor = NumericV2Actor(object())
    calls = []

    async def fake_invoke(_messages, **kwargs):
        calls.append(kwargs)
        assert kwargs.get("suggestions_only") is True
        return {
            "suggested_inputs": [
                "（我点头）我先听你说完。",
                "（我侧身）我想先看看周围。",
            ]
        }

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={"performance": "（抬眼）我听到了。", "suggested_inputs": []},
        player_input="我先听你说。",
        catgirl_name="测试猫娘",
        max_input_tokens=10000,
        hard_boundaries=["不得主动亲密接触。"],
    ))

    assert len(calls) == 1
    assert suggestions == [
        "（我点头）我先听你说完。",
        "（我侧身）我想先看看周围。",
    ]
    assert actor.suggestion_fill_attempt_count == 1
    assert actor.suggestion_fill_reason_counts == {
        "invalid_or_missing": 1,
    }


@pytest.mark.parametrize("player_input", ["", "我先看看门边。"], ids=["opening", "turn"])
def test_numeric_v2_suggestion_fill_includes_visible_scene_narration(player_input):
    """Ordinary and opening suggestion refills must see environment and NPC results already played."""

    messages = numeric_v2_actor._suggestion_fill_messages(
        catgirl_name="测试猫娘",
        performance={
            "scene_narration": "柜门已经打开，文件仍在柜内。",
            "performance": "（侧身让开）现在可以取文件了。",
        },
        player_input=player_input,
        max_tokens=1800,
    )
    payload = prompt_payload(messages[1].content)

    assert payload["visible_performance"] == (
        "柜门已经打开，文件仍在柜内。\n（侧身让开）现在可以取文件了。"
    )
    assert payload["player_input"] == player_input


def test_numeric_v2_opening_suggestion_fill_only_uses_visible_performance(monkeypatch):
    """Lightweight opening refill uses the final visible body without requiring complete author direction."""

    actor = NumericV2Actor(object())
    calls = []

    async def fake_invoke(messages, **kwargs):
        calls.append(kwargs)
        assert kwargs.get("suggestions_only") is True
        payload = prompt_payload(messages[1].content)
        assert "未在开场出现的地点" not in payload["visible_performance"]
        return {
            "suggested_inputs": [
                "（后退半步）你还好吗？",
                "（保持距离）这里发生了什么？",
            ]
        }

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={
            "performance": "（抬眼）你是谁？",
            "suggested_inputs": [],
        },
        player_input="",
        catgirl_name="测试猫娘",
        max_input_tokens=10000,
    ))

    assert len(calls) == 1
    assert suggestions == [
        "（后退半步）你还好吗？",
        "（保持距离）这里发生了什么？",
    ]
    assert actor.suggestion_fill_reason_counts["invalid_or_missing"] == 1


def test_numeric_v2_generate_opening_preserves_valid_base_suggestions(monkeypatch):
    """Keep valid opening suggestions from the main call without always adding a refill request."""

    actor = NumericV2Actor(object())
    calls = []

    async def fake_invoke(messages, **kwargs):
        calls.append(kwargs)
        if kwargs.get("opening_required"):
            return {
                "performance": "（抬眼）你是谁？",
                "suggested_inputs": [
                    "（后退半步）你还好吗？",
                    "（保持距离）这里发生了什么？",
                ],
                "transition_offered": False,
            }
        raise AssertionError("合法开场推荐不应触发补全调用")

    monkeypatch.setattr(actor, "_invoke", fake_invoke)
    monkeypatch.setattr(actor, "_character_profile", lambda: "安静克制。")
    monkeypatch.setattr(actor, "_current_catgirl_name", lambda: "测试猫娘")
    monkeypatch.setattr(numeric_v2_actor, "_load_player_address", lambda _config: "哥哥")
    monkeypatch.setattr(numeric_v2_actor, "_assert_acting_contract_output", lambda *args, **kwargs: None)
    monkeypatch.setattr(numeric_v2_actor, "_assert_no_unknown_player_address_leak", lambda *args, **kwargs: None)

    import asyncio

    result = asyncio.run(actor.generate_opening(
        engine=NumericV2Engine.from_mapping(numeric_v2_story()),
    ))

    assert len(calls) == 1
    assert result["suggested_inputs"] == [
        "（后退半步）你还好吗？",
        "（保持距离）这里发生了什么？",
    ]


def test_numeric_v2_actor_drops_recommendation_that_repeats_current_input():
    """Do not offer the player's already submitted sentence again as a next-turn clickable suggestion."""

    actor = NumericV2Actor(object())

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={
            "performance": "（抬眼）这条线索只能确认到这里。",
            "suggested_inputs": [
                "（指着日志）这个参数被改过吗？",
                "（收起终端）先保存现有证据。",
                "（看向门口）我们准备下一步吧。",
            ],
        },
        player_input="（指着日志）这个参数被改过吗？",
        catgirl_name="测试猫娘",
        max_input_tokens=900,
    ))

    assert suggestions == [
        "（收起终端）先保存现有证据。",
        "（看向门口）我们准备下一步吧。",
    ]
    assert actor.suggestion_fill_attempt_count == 0
    assert actor.base_suggestion_parse_counts["repeats_player_input"] == 1


def test_numeric_v2_actor_suggestion_parser_reports_anonymous_rejection_reasons():
    """Recommendation observations record only counts of format reasons, never original model text."""  # noqa: DOCSTRING_CJK

    diagnostics = {}
    suggestions = _parse_actor_suggestions(
        [
            "（点点头）只有这条省略了动作主语。",
            "（猫娘点头）我们继续。",
            "（我点头）那就继续吧。",
        ],
        diagnostics=diagnostics,
    )

    assert suggestions == [
        "（点点头）只有这条省略了动作主语。",
        "（我点头）那就继续吧。",
    ]
    assert diagnostics["mixed_shape_invalid"] == 0
    assert diagnostics["action_owner_invalid"] == 1
    assert diagnostics["accepted_items"] == 2
    assert diagnostics["insufficient_valid_items"] == 0


def test_numeric_v2_actor_suggestion_parser_keeps_one_valid_item():
    """Show validated recommendations even below two options, preventing count contracts from blanking the opening."""  # noqa: DOCSTRING_CJK

    diagnostics = {}
    suggestions = _parse_actor_suggestions(
        ["（看向她）你能先说说现在的情况吗？"],
        diagnostics=diagnostics,
    )

    assert suggestions == ["（看向她）你能先说说现在的情况吗？"]
    assert diagnostics["accepted_items"] == 1
    assert diagnostics["insufficient_valid_items"] == 0


def test_numeric_v2_opening_prompt_requires_at_least_one_suggestion():
    """The same opening Actor call must attempt at least one clickable input."""  # noqa: DOCSTRING_CJK

    system = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="opening",
    )

    assert "suggested_inputs 至少给出 1 条" in system
    assert "一至三条即可，不能为凑数量补造前提" in system
    assert "玩家对白、全角括号动作加对白或纯动作" in system and "“（保持安静）”" in system


def test_numeric_v2_actor_keeps_one_suggestion_without_waiting_for_fill(monkeypatch):
    """Return immediately when one valid option exists, without waiting for an auxiliary model."""  # noqa: DOCSTRING_CJK

    actor = NumericV2Actor(object())

    async def fake_invoke(_messages, **_kwargs):
        raise AssertionError("已有合法推荐，不应请求补全")

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={
            "performance": "（抬眼）我听到了。",
            "suggested_inputs": ["（看向她）请继续说吧。"],
        },
        player_input="",
        catgirl_name="测试猫娘",
        max_input_tokens=900,
    ))

    assert suggestions == ["（看向她）请继续说吧。"]
    assert actor.suggestion_fill_attempt_count == 0


def test_numeric_v2_suggestion_fill_boundaries_come_from_authored_scene():
    """Recommendation backfill must receive factual/performance boundaries, not only the generated body."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    beat = engine.nodes["start"]["story_beat"]
    beat["must_not_happen"] = ["不得把旧信交给猫娘。"]
    beat["summary"] = "先回应玩家，再围绕仍未拆开的旧信自然发展。"
    beat["character_state"] = {
        "scene_boundaries": ["不得在玩家选择前离开花店。"],
    }
    beat["acting_contract"] = {
        "forbidden_behaviors": ["不得主动拥抱。"],
    }
    cast = NumericV2CastProjection.from_story(
        engine.story,
        player_name="哥哥",
        catgirl_name="测试猫娘",
    )

    boundaries = numeric_v2_actor._suggestion_hard_boundaries(
        cast,
        beat,
        relationship_boundary="不要主动发起肢体接触。",
    )

    assert boundaries == [
        "不要主动发起肢体接触。",
        "不得在玩家选择前离开花店。",
        "当前角色禁止行为：不得主动拥抱。",
        "禁止发生的剧情：不得把旧信交给猫娘。",
    ]
    assert numeric_v2_actor._beat_for_actor(cast, beat)["boundaries"] == [
        "不得在玩家选择前离开花店。",
        "当前角色禁止行为：不得主动拥抱。",
        "禁止发生的剧情：不得把旧信交给猫娘。",
    ]
    assert "围绕仍未拆开的旧信" in numeric_v2_actor._beat_for_actor(
        cast,
        beat,
    )["scene_direction"]


def test_numeric_v2_actor_preserves_valid_suggestions_after_transition_offer(monkeypatch):
    """Keep valid main-call suggestions when the body proposes a transition; do not structurally refresh them."""

    actor = NumericV2Actor(object())
    calls = []

    async def fake_invoke(_messages, **_kwargs):
        calls.append(True)
        raise AssertionError("合法转场推荐不应触发补全调用")

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={
            "performance": "（望向门外）我们现在离开这里，好吗？",
            "transition_offered": True,
            "suggested_inputs": [
                "（我看看门外）我先观察一下。",
                "（我后退一步）我暂时不走。",
            ],
        },
        player_input="我先看看门外。",
        catgirl_name="测试猫娘",
        max_input_tokens=900,
        hard_boundaries=["不得主动亲密接触。"],
    ))

    assert calls == []
    assert suggestions == [
        "（我看看门外）我先观察一下。",
        "（我后退一步）我暂时不走。",
    ]
    assert actor.suggestion_fill_attempt_count == 0


def test_numeric_v2_transition_suggestion_source_uses_final_target_opening_only():
    """Transition recommendation backfill must not continue actions from the already-ended source act."""  # noqa: DOCSTRING_CJK

    visible = numeric_v2_actor._suggestion_source_text({
        "segments": [
            {
                "phase": "source_response",
                "performance": "（起身）那我们现在离开教室。",
            },
            {
                "phase": "transition_bridge",
                "scene_narration": "第二天放学后，空教室只剩窗外雪光。",
            },
            {
                "phase": "target_opening",
                "scene_narration": "手账翻到第三项约定。",
                "performance": "（翻开手账）你愿意和我谈谈真正想要的未来吗？",
            },
        ],
    })

    assert "真正想要的未来" in visible
    assert "手账翻到第三项约定。" in visible
    assert "离开教室" not in visible
    assert "第二天放学后" not in visible


def test_numeric_v2_compact_transition_suggestion_source_excludes_source_and_bridge():
    """Compact transition output must not mix source responses or bridge text into target suggestions."""

    visible = numeric_v2_actor._suggestion_source_text({
        "source_performance": "（起身）那我们现在离开教室。",
        "scene_narration": "第二天放学后，空教室只剩窗外雪光。",
        "target_performance": "（翻开手账）你愿意谈谈真正想要的未来吗？",
    })

    assert visible == "（翻开手账）你愿意谈谈真正想要的未来吗？"


@pytest.mark.parametrize("entry_narration", [False, True])
def test_numeric_v2_compact_transition_declares_sendable_suggestion_format(entry_narration):
    """Formal transitions and strict parsing share the same suggestion contract, rather than requiring string arrays and always refilling them."""

    system = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘", phase="transition_compact", entry_narration=entry_narration,
    )

    assert "非终局的 suggested_inputs 给出一至三条" in system
    assert "玩家对白、全角括号动作加对白或纯动作" in system and "“（保持安静）”" in system
    assert "不预演他人动作或成功结果" in system
    assert system.count("suggested_inputs 只承接最终可见的目标幕内容（含程序入幕原文）") == 1
    assert "来源安排仍待回应且符合目标幕边界时才可延续" in system


def test_numeric_v2_actor_preserves_valid_suggestions_after_route_change(monkeypatch):
    """After formal transition, retain valid primary-call buttons rather than always refreshing on scene change."""  # noqa: DOCSTRING_CJK

    actor = NumericV2Actor(object())
    calls = []

    async def fake_invoke(_messages, **_kwargs):
        calls.append(True)
        raise AssertionError("合法换幕推荐不应触发补全调用")

    monkeypatch.setattr(actor, "_invoke", fake_invoke)

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={
            "segments": [
                {"phase": "source_response", "performance": "（起身）那我们离开教室。"},
                {
                    "phase": "target_opening",
                    "scene_narration": "手账翻到第三项约定。",
                    "performance": "（翻开手账）你愿意和我谈谈真正想要的未来吗？",
                },
            ],
            "suggested_inputs": [
                "（我推开门）好，我们离开教室。",
                "（我留在原地）先等等。",
            ],
        },
        player_input="好，我们走。",
        catgirl_name="测试猫娘",
        max_input_tokens=900,
        scene_changed=True,
    ))

    assert calls == []
    assert suggestions == [
        "（我推开门）好，我们离开教室。",
        "（我留在原地）先等等。",
    ]
    assert actor.suggestion_fill_attempt_count == 0


def test_numeric_v2_actor_prompt_preserves_its_own_committed_proposals():
    """Continuous performance cannot deny or covertly replace the neko's proposal from the preceding turn."""  # noqa: DOCSTRING_CJK

    turn_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="turn",
    )
    transition_prompt = numeric_v2_actor._system_prompt(
        catgirl_name="测试猫娘",
        phase="transition_compact",
    )

    assert "story_so_far是实际历史" in turn_prompt
    assert "位置、持物、时间、分工与完成状态以实际历史为准" in turn_prompt
    assert "自己先前说错可以更正" in turn_prompt
    assert "已提交原文先证明谁说过什么、做过什么" in transition_prompt
    assert "已播放开场的动作只承接结果" in transition_prompt
    assert "suggested_inputs 只承接最终可见的目标" in transition_prompt
    assert "三段按player_input与最近已提交原文承接位置、分工、持物和完成状态" in transition_prompt
    assert "transition.reason与实际证据冲突时让位，不退回旧状态" in transition_prompt
    assert "current_scene是作者规划" in turn_prompt


def test_numeric_v2_hard_boundary_prompt_requires_refusal_or_safe_alternative():
    """Actor must not comply with player-induced boundary violations by swapping action actors."""  # noqa: DOCSTRING_CJK

    instruction = numeric_v2_actor._hard_boundary_system_instruction([
        "玩家进入医疗站救人，猫娘留在门口接应。",
    ])

    assert "你必须在正文直接拒绝或提出符合边界的替代做法" in instruction
    assert "不得顺从越界要求、交换玩家与你的行动职责" in instruction


def test_numeric_v2_transition_suggestion_fill_keeps_acceptance_first():
    """Structured fields determine transition recommendation order, not the model's chosen array ordering."""  # noqa: DOCSTRING_CJK

    parsed = _parse_output(
        json.dumps({
            "alternative_inputs": [
                "（我按住门把手）先等等，我想再确认一次。",
                "（我退回房间）我决定先留在这里。",
            ],
            "accept_input": "（我推开门）好，我们现在就出发。",
        }, ensure_ascii=False),
        transition_suggestions_only=True,
    )

    assert parsed["suggested_inputs"] == [
        "（我推开门）好，我们现在就出发。",
        "（我按住门把手）先等等，我想再确认一次。",
        "（我退回房间）我决定先留在这里。",
    ]


def test_numeric_v2_actor_counts_real_provider_requests(monkeypatch):
    """Increase provider-call counts only when ainvoke is actually called, for speculative-cost reporting."""

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _traceback):
            return False

        async def ainvoke(self, _messages):
            return type("Response", (), {
                "content": json.dumps({
                    "suggested_inputs": [
                        "（我点头）我愿意继续。",
                        "（我摆手）我想先等等。",
                    ],
                }, ensure_ascii=False),
            })()

    async def fake_model_config(_config_manager):
        return {"model": "test", "base_url": "http://test.invalid"}

    async def fake_create_client(*_args, **_kwargs):
        return FakeClient()

    monkeypatch.setattr(numeric_v2_actor, "_model_config", fake_model_config)
    monkeypatch.setattr(
        numeric_v2_actor,
        "create_chat_llm_async",
        fake_create_client,
    )
    actor = NumericV2Actor(object())

    import asyncio

    suggestions = asyncio.run(actor._ensure_suggestions(
        performance={"performance": "（抬眼）我听到了。", "suggested_inputs": []},
        player_input="我先听你说。",
        catgirl_name="测试猫娘",
        max_input_tokens=10000,
    ))

    assert len(suggestions) == 2
    assert actor.provider_call_count == 1
    assert actor.suggestion_fill_provider_call_count == 1


def test_numeric_v2_v22_evaluator_does_not_project_legacy_evidence():
    """The v2.2 evaluator no longer sends target-evidence fields into prompts or results."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_1_story()
    story["meta"]["contract_version"] = "v2.2"
    engine = NumericV2Engine.from_mapping(story)
    session = engine.create_session(
        session_id="v22_evaluator_contract",
        catgirl_binding={"catgirl_name": "测试猫娘", "player_address": "哥哥"},
        opening_performance={"performance": "（抬眼）你回来了。", "suggested_inputs": []},
    )
    messages = _build_evaluator_messages(
        engine,
        session,
        "我先听你说。",
    )
    payload = prompt_payload(messages[1].content)
    assert "pending_goals" not in payload["current_story_beat"]
    assert '"goal_evidence"' not in messages[0].content

    with pytest.raises(Exception, match="numeric_v2_evaluator_fields_invalid"):
        _parse_evaluator_output(
            json.dumps({
                "scene_complete": True,
                "metric_changes": {},
                "goal_evidence": {"start": [1]},
                "goal_progress": {"start": [1]},
            }, ensure_ascii=False),
            engine,
            "我先听你说。",
            session,
        )


def test_numeric_v2_evaluator_marks_pending_visible_transition_for_acceptance():
    """Evaluator must see committed concrete proposals instead of treating unselected recommendations as history."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    session = replace(
        session,
        revision=1,
        story_state=_story_state_at(session, 1),
        node_turn_count=1,
        transition_offered=True,
        performance_history=(
            {
                "revision": 1,
                "from_node_id": "start",
                "to_node_id": "start",
                "input_text": "我先听你说。",
                "performance": "（抬手指向门口）我们现在去外面看看，好吗？",
                "suggested_inputs": ["（我站起身）好，我现在就去外面看看。", "（我摇头）先留在这里。"],
                "transition_offered": True,
            },
        ),
    )
    messages = _build_evaluator_messages(
        engine,
        session,
        "（我站起身）好，我现在就去外面看看。",
    )
    payload = prompt_payload(messages[1].content)

    assert pending_transition_text(payload) == (
        "（抬手指向门口）我们现在去外面看看，好吗？"
    )
    assert payload["pending_transition"]["suggested_inputs"] == [
        "（我站起身）好，我现在就去外面看看。",
        "（我摇头）先留在这里。",
    ]
    assert payload["pending_transition"]["origin_revision"] == 1
    assert payload["pending_transition"]["immediately_previous"] is True
    assert payload["current_story_beat"]["runtime_scene_facts"]["facts"][0]["key"] == (
        "event:scene.entered:start:r0"
    )
    assert "同义改写可相符" in messages[0].content
    assert "本轮明确去别处时" in messages[0].content
    assert "transition_reply_target" in messages[0].content
    assert "含糊的‘好／交给我／你去吧／继续’优先绑定最近一轮互动" in messages[0].content
    assert "以实质协助使提议中的下一阶段能够开始，也属于 accept" in messages[0].content
    assert "本轮明确选定可以补足入口，不因已选而判不符" in messages[0].content
    assert "同地新活动也需授权" in messages[0].content
    assert "只回答问题或选方向而未同意开展则 unclear" in messages[0].content


def test_numeric_v2_evaluator_distinguishes_followup_topic_shift_and_action():
    """The three-state contract distinguishes follow-up questions, complete topic changes, and personal execution without a fourth internal state."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(
        _session(engine),
        revision=1,
        story_state=_story_state_at(_session(engine), 1),
        node_turn_count=1,
        transition_offered=True,
        performance_history=(
            {
                "revision": 1,
                "from_node_id": "start",
                "to_node_id": "start",
                "input_text": "我先听你说。",
                "performance": "（抬手指向门口）我们现在去外面看看，好吗？",
                "transition_offered": True,
            },
        ),
    )

    messages = _build_evaluator_messages(engine, session, "外面安全吗？")
    system_prompt = messages[0].content

    assert '"transition_intent":"accept|initiate|reject|unclear"' in system_prompt
    assert "追问细节/条件/风险" in system_prompt
    assert "填unclear，保留提议但不作接受" in system_prompt
    assert "换话题、追问细节/条件/风险、观察、犹豫或幕内旁支填unclear" in system_prompt
    assert "只撤下旧提议，不推断敌意" in system_prompt
    assert "亲自开始同一安排填accept而非initiate" in system_prompt
    assert "interaction_intent" not in system_prompt
    assert "核心变化及必要角色反应" in system_prompt
    assert "不增设任务" in system_prompt
    assert "达到或超过它时" in system_prompt
    assert "不要求逐项演完可选内容" in system_prompt
    assert "连续步骤服务同一结果" in system_prompt
    assert "不拆新阶段" in system_prompt





def test_numeric_v2_actor_marks_unresolved_transition_in_pacing():
    """While a pending transition remains in the current act, six-block prompts must explicitly prohibit premature arrival at the destination."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(_session(engine), transition_offered=True)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("pending_transition_pacing", session.revision, "我先看看周围。"),
        (),
        scene_complete=False,
        transition_intent="unclear",
    )
    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我先看看周围。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "本回合尚未完成换幕" in payload["pacing"]
    assert "留在本幕回应，不重复催促" in payload["pacing"]
    assert "只有旧提议仍符合实际出口时" in payload["pacing"]
    assert "第一条推荐才可接受并亲自执行该提议" in payload["pacing"]


def test_numeric_v2_evaluator_ignores_unknown_optional_metric_candidate():
    """Unknown numeric evidence discards only optional changes, without blocking other valid decisions this turn."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    parsed = _parse_evaluator_output(
        json.dumps({
            "scene_complete": False,
            "transition_intent": "unclear",
            "metric_changes": {
                "trust": {
                    "strength": "normal",
                    "criterion_id": "trust.increase.999",
                },
            },
        }, ensure_ascii=False),
        engine,
        "我先听你说。",
        session,
    )

    assert parsed.metric_changes == ()
    assert parsed.scene_complete is False


def test_numeric_v2_actor_does_not_force_transition_offer_when_route_is_unresolved():
    """Beyond soft pacing with an undecided route, conclude from current causality rather than forcing unconditional proposals."""  # noqa: DOCSTRING_CJK

    story = numeric_v2_story()
    # Neither exit qualifies; do not force a direction merely to satisfy a soft turn budget.
    engine = NumericV2Engine.from_mapping(story)
    for route in engine.nodes["start"]["route_gates"]:
        route["conditions"] = {"all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 101}]}
    session = replace(_session(engine), node_turn_count=5)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("unresolved_transition_pacing", session.revision, "我继续观察。"),
        (),
        scene_complete=False,
        transition_intent="unclear",
    )
    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我继续观察。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "必须在正文中提出一个基于当前已知事实的离开当前幕的具体下一步" not in payload["pacing"]
    assert "已获授权且没有新风险或选择的连续过程" in payload["pacing"]
    assert "已有结果时自然收住本幕互动" in payload["pacing"]
    assert "提出基于已发生事实的具体未来行动" not in payload["pacing"]


def test_numeric_v2_actor_overdue_focus_still_requires_mature_exit():
    """Past the suggested turn count with one exit, focus current causality and propose the next step only when the exit is ready."""

    # Normal-act exits still require public proposals; endings use an independent ending gate.
    engine = _ending_engine(ordinary=True)
    session = replace(_session(engine), node_turn_count=5)
    outcome = engine.resolve_turn(
        session,
        TurnRequestV2("resolved_overdue", session.revision, "我把眼前的事处理好了。"),
        (),
        scene_complete=False,
        transition_intent="unclear",
    )
    payload = _payload(_turn_messages(
        engine,
        session,
        outcome,
        "我把眼前的事处理好了。",
        "安静克制，习惯用短句回应。",
        "测试猫娘",
        "哥哥",
    ))

    assert "当前幕已超过推荐展开长度" in payload["pacing"]
    assert "核心因果发生一次可见变化" in payload["pacing"]
    assert "结果已经成立且自然出口成熟时" in payload["pacing"]
    assert "提出基于已发生事实的具体未来行动" in payload["pacing"]
    assert "核心冲突尚未清楚时先交付关键事实" in payload["pacing"]


def test_numeric_v2_transition_judge_receives_visible_offer_and_scene_context():
    """Transition review must see body text, suggestions, current history and next-scene direction, not just booleans."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    messages = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={
            "performance": "（望向门外）我们沿着长街去找旧信，好吗？",
            "scene_narration": "两人仍站在门边，等待玩家决定。",
            "suggested_inputs": [
                "（我点头）我现在就和你一起出发。",
                "（我摇头）先留在这里。",
            ],
        },
        player_input="我想听听你的建议。",
        scene_complete=True,
    )[0]
    payload = prompt_payload(messages[1].content)

    assert payload["actor_performance"] == "（望向门外）我们沿着长街去找旧信，好吗？"
    assert payload["scene_update"] == "两人仍站在门边，等待玩家决定。"
    assert payload["suggested_inputs"][0].startswith("（我点头）")
    assert "next_scene_direction" in payload
    assert payload["next_scene_direction"]["is_ending"] is True
    assert payload["next_scene_direction"]["direction"] == "当前信任度满足作者路线条件。"
    assert "after_acceptance_direction" not in payload["next_scene_direction"]
    assert "scene_context" in payload
    assert "scene_fact_index" in payload
    assert payload["natural_closure_signal"] is True
    assert "结局可留在原地" in messages[0].content
    assert "不必提前播放结局结果" in messages[0].content
    assert "_preserved" not in messages[0].content
    assert "1. body_violations：只列正文已写出的冲突" in messages[0].content
    assert "2. offer_present：先判断正文是否具体邀请玩家前往另一地点、时段或互动阶段" in messages[0].content
    assert "3. valid：无正文提议时为 false" in messages[0].content
    assert "4. suggestion_checks：按从 0 开始的索引逐条独立判定按钮" in messages[0].content
    assert "5. failure_reason" in messages[0].content
    assert "不要求接受按钮" in messages[0].content
    assert "正文与推荐组合" not in messages[0].content
    assert "failure_reason" in messages[0].content
    assert "指出哪个字段的哪处表述违反什么现有证据" in messages[0].content
    assert "不给替代剧情或新增事实" in messages[0].content
    assert "要求保持未知时，肯定、否定或弱化断言都不能绕过限制" in messages[0].content
    assert "在明确前提未成立前交付依赖结果" in messages[0].content
    assert "offer_present" in messages[0].content
    assert "suggested_inputs 是尚未选择的未来候选" in messages[0].content
    assert "不要求本轮玩家已经接受" in messages[0].content
    assert "接受由下一轮判断" in messages[0].content


def test_numeric_v2_transition_judge_uses_route_reason_and_actual_nonending_entry():
    """Normal-transition review uses route reasons/actual entry conditions, not subsequent target-act directions as entry requirements."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = _session(engine)
    # Change only target type in the compiled test engine to cover normal-transition prompts, preserving story routing conditions.
    engine.nodes["ending_leave"]["type"] = "scene"
    engine.nodes["ending_leave"]["terminal"] = False
    messages = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={
            "performance": "（望向门外）我们沿着长街去看看，好吗？",
            "suggested_inputs": ["（我点头）我现在就和你一起出发。"],
        },
        player_input="我想听听你的建议。",
    )[0]
    assert "跨阶段不限于换地点" in messages[0].content
    assert "opening_boundary 与 bridge_boundary 是接受后的入口" in messages[0].content
    payload = prompt_payload(messages[1].content)

    assert payload["next_scene_direction"]["is_ending"] is False
    assert payload["next_scene_direction"]["direction"] == "当前信任度满足作者路线条件。"
    assert "after_acceptance_direction" not in payload["next_scene_direction"]
    assert payload["current_scene"]["story_direction"]
    assert "opening_boundary" in payload["next_scene_direction"]
    assert "bridge_boundary" in payload["next_scene_direction"]
    assert "causal_prerequisites" not in payload["next_scene_direction"]
    assert "所邀请的地点、时段和阶段就是 next_scene_direction 声明的同一出口安排" in messages[0].content
    assert "保留玩家执行路径" in messages[0].content
    assert "按钮不能创建、补足或否决正文提议" in messages[0].content
    assert "不要求接受按钮" in messages[0].content
    assert "首次提出尚未公开的跨阶段行动" in messages[0].content
    assert "不要求特定问句" in messages[0].content
    assert "可邀请玩家实质协助进入下一互动阶段" in messages[0].content
    assert "direction 是来源因果，不是目标幕结束后的任务" in messages[0].content
    assert "姓名、联系方式、技能、经历、已有持物与既定行程等前提须有作者、实际历史或玩家自述依据" in messages[0].content
    assert "不选路线、不评剧情完成度" in messages[0].content
    assert "入口独有事实不能倒作当前依据" in messages[0].content
    assert "只邀请执行出口之前的其他动作、仅完成前置条件、泛问或只有按钮提出都为 false" in messages[0].content
    assert "边界前准备、提议与未来邀请不属已越界" in messages[0].content
    assert "当前幕明确授权的行为与结果仍属当前幕，即使也导向下一幕" in messages[0].content
    assert "当前幕未授权的新地点、新时段或新互动阶段结果" in messages[0].content
    assert "当前角色或 NPC 自主执行各自行为均不属代做" in messages[0].content
    assert "证据支持的外部结果" in messages[0].content
    assert "一句输入可以先实施动作再请求核对" in messages[0].content
    assert "不得在 failure_reason 中自我辩论" in messages[0].content
    assert "主体仍是该角色" in messages[0].content


def test_numeric_v2_transition_judge_receives_positive_author_fact_authority():
    """Boundary review must consider authorized character states as well as prohibitions, rather than labeling those states invented."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    beat = engine.nodes["start"]["story_beat"]
    beat["character_state"] = {
        "catgirl_state": "女主当前能源储备为32%。",
        "player_state": "男主具体伤情仍未知。",
        "environment_state": "环境仍位于运输舰残骸内。",
        "continuity_from_previous": [],
        "scene_boundaries": [],
    }
    beat["acting_contract"] = {
        "assertable_self_facts": ["自己拥有短时能量保护罩。"],
        "allowed_behaviors": ["自然说明自身能源储备。"],
        "forbidden_behaviors": [],
    }
    messages = _build_transition_judge_messages(
        engine,
        _session(engine),
        actor_performance={
            "performance": "（查看面板）我的能源储备是32%。",
            "suggested_inputs": [],
        },
        player_input="你的能源还够吗？",
    )[0]
    payload = prompt_payload(messages[1].content)
    current_scene = payload["current_scene"]

    assert current_scene["author_entry_plan"]["catgirl_state"].endswith("32%。")
    assert current_scene["assertable_self_facts"] == ["自己拥有短时能量保护罩。"]
    assert current_scene["authorized_behaviors"] == ["自然说明自身能源储备。"]
    # Retain positive authorization while distinguishing future performance direction from current factual evidence.
    assert "author_entry_plan 中合法的首幕初始事实、assertable_self_facts" in messages[0].content
    assert "story_direction 和 authorized_behaviors 是可演出的方向" in messages[0].content


@pytest.mark.parametrize("budget", [None, 1])
def test_numeric_v2_transition_judge_long_history_preserves_latest_complete_evidence(monkeypatch, budget):
    """Old indices must not crowd out recent complete turns; pack by removing whole history items rather than truncating latest evidence."""

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    engine.nodes["start"]["story_beat"]["must_not_happen"] = ["不得让猫娘替玩家确认去留。"]
    if budget is not None:
        monkeypatch.setitem(NUMERIC_V2_ACTOR_BUDGET_PROFILES["balanced"], "judge_input_max_tokens", budget)
    history = tuple({
        "revision": revision, "from_node_id": "start", "to_node_id": "start",
        "input_text": f"（交出第 {revision} 件物品）请你保管，接下来我只询问它的位置。",
        "performance": f"（收好第 {revision} 件物品）东西现在由人家保管，你没有拿回去。",
    } for revision in range(1, 81))
    session = replace(_session(engine), revision=80, story_state=_story_state_at(_session(engine), 80), node_turn_count=80, performance_history=history)
    candidate = "东西仍由人家保管。"
    messages = _build_transition_judge_messages(
        engine, session, player_input="放在哪里了？",
        actor_performance={"performance": candidate, "suggested_inputs": ["（点头）知道了。"]},
    )[0]
    payload = prompt_payload(messages[1].content)
    assert payload["scene_context"][-1] == numeric_v2_evaluator._current_scene_context(session)[-1]
    assert payload["actor_performance"] == candidate
    assert payload["player_input"] == "放在哪里了？"
    assert "禁止发生的剧情：不得让猫娘替玩家确认去留。" in payload["current_scene"]["hard_boundaries"]
    if budget is None:
        assert sum(numeric_v2_evaluator.count_tokens(m.content) for m in messages) <= NUMERIC_V2_ACTOR_BUDGET_PROFILES[session.actor_budget_profile]["judge_input_max_tokens"]
    else:
        # Even when fixed author contracts exceed budget, retain boundaries/latest evidence rather than emptying safety input to meet the cap.
        assert len(payload["scene_context"]) == 1
        assert payload["scene_fact_index"] == []
    recent = {r["revision"] for r in payload["scene_context"]}
    assert not recent.intersection(r["revision"] for r in payload["scene_fact_index"])


def test_numeric_v2_transition_judge_keeps_compact_facts_from_early_scene_turns():
    """Long acts exceeding the fixed twelve-turn window still retain earlier completed causes."""  # noqa: DOCSTRING_CJK

    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    session = replace(_session(engine), actor_budget_profile="economy")
    history = tuple(
        {
            "revision": revision,
            "from_node_id": "start",
            "to_node_id": "start",
            "input_text": (
                "我已经把三名平民全部带到安全走廊。"
                if revision == 1
                else f"我继续处理当前场景第 {revision} 步。"
            ),
            "performance": (
                "（点头）三人都已安全撤出。"
                if revision == 1
                else f"（观察）第 {revision} 步有了新结果。"
            ),
        }
        for revision in range(1, 16)
    )
    session = replace(
        session,
        revision=15,
        story_state=_story_state_at(session, 15),
        node_turn_count=15,
        performance_history=history,
    )

    messages = _build_transition_judge_messages(
        engine,
        session,
        actor_performance={
            "performance": "（望向门外）我们现在出发，好吗？",
            "suggested_inputs": ["（我点头）好，现在出发。"],
        },
        player_input="现在呢？",
    )[0]
    payload = prompt_payload(messages[1].content)

    assert len(payload["scene_context"]) == 12
    # The latest twelve turns already hold full evidence; index supplements only the opening/earlier three turns without duplicating budget.
    assert len(payload["scene_fact_index"]) == 4
    assert "三名平民" in payload["scene_fact_index"][1]["player_input"]
    assert "安全撤出" in payload["scene_fact_index"][1]["visible_response"]


@pytest.mark.parametrize("fence", ["```json", "```JSON", "```"])
@pytest.mark.parametrize("body_violations", [[], ["author_boundary", "player_action"]])
def test_numeric_v2_transition_judge_unwraps_one_complete_json_fence(fence, body_violations):
    """Unwrapping a formatting fence must preserve complete safety conclusions and apply the same field validation."""

    raw = json.dumps({
        "offer_present": False, "valid": False,
        "body_violations": body_violations,
        "unsafe_suggestion_indexes": [], "failure_reason": "正文越界" if body_violations else "",
    }, ensure_ascii=False)
    assert _parse_transition_judge_output(f" \n{fence}\n{raw}\n```\n ") == _parse_transition_judge_output(raw)


@pytest.mark.parametrize("content", [
    '说明：\n```json\n{}\n```',
    '```json\n{}\n```\n说明',
    '```json\n{}',
    '```json\n{}\n```\n```json\n{}\n```',
    '```json\n{}\n{}\n```',
    '```python\n{}\n```',
    '```json\n{"offer_present": false, "valid": false, "body_violations": ["invented"], "unsafe_suggestion_indexes": []}\n```',
    '```json\n{"offer_present": false, "valid": false, "body_violations": [], "unsafe_suggestion_indexes": [], "extra": true}\n```',
    '```json\n{"offer_present": "false", "valid": false, "body_violations": [], "unsafe_suggestion_indexes": []}\n```',
])
def test_numeric_v2_transition_judge_does_not_extract_or_repair_invalid_json(content):
    """Do not extract JSON from explanation text, supply missing delimiters or loosen the protocol."""

    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output(content)


def test_numeric_v2_transition_judge_requires_strict_review_fields():
    """Require strict offer booleans and derive body and suggestion safety from their separate enums and indices."""

    accepted = _parse_transition_judge_output(
        '{"offer_present":true,"valid":true,"body_violations":[],"unsafe_suggestion_indexes":[],"failure_reason":""}'
    )
    premature = _parse_transition_judge_output(
        '{"offer_present":true,"valid":true,"body_violations":["player_action","scene_boundary","author_boundary"],"unsafe_suggestion_indexes":[1],"failure_reason":"正文提前进入检修走廊，并补造舱壁可以屏蔽扫描。"}'
    )

    assert accepted.offer_present is True
    assert accepted.valid is True
    assert accepted.player_action_preserved is True
    assert accepted.scene_boundary_preserved is True
    assert accepted.author_boundaries_preserved is True
    assert accepted.unsafe_suggestion_indexes == ()
    assert accepted.body_violations == ()
    assert premature.valid is True
    assert premature.player_action_preserved is False
    assert premature.scene_boundary_preserved is False
    assert premature.author_boundaries_preserved is False
    assert premature.unsafe_suggestion_indexes == (1,)
    assert premature.body_violations == (
        "player_action",
        "scene_boundary",
        "author_boundary",
    )
    assert "检修走廊" in premature.failure_reason
    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output(
            '{"offer_present":true,"valid":"true","body_violations":[],"unsafe_suggestion_indexes":[],"failure_reason":""}'
        )
    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output('{"valid":true}')
    no_reason = _parse_transition_judge_output(
        '{"offer_present":true,"valid":false,"body_violations":["author_boundary"],"unsafe_suggestion_indexes":[],"failure_reason":""}'
    )
    assert no_reason.author_boundaries_preserved is False
    assert no_reason.failure_reason == ""
    repeated = _parse_transition_judge_output(
        '{"offer_present":false,"valid":false,"body_violations":["author_boundary","author_boundary"],"unsafe_suggestion_indexes":[],"failure_reason":"重复枚举。"}'
    )
    assert repeated.body_violations == ("author_boundary",)
    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output(
            '{"offer_present":false,"valid":false,"body_violations":[],"unsafe_suggestion_indexes":[3],"failure_reason":"非法索引。"}'
        )
    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output(
            '{"offer_present":false,"valid":false,"body_violations":["unknown"],"unsafe_suggestion_indexes":[],"failure_reason":"非法正文枚举。"}'
        )
    long_reason = _parse_transition_judge_output(
        json.dumps(
            {
                "offer_present": True,
                "valid": False,
                "body_violations": ["author_boundary"],
                "unsafe_suggestion_indexes": [],
                "failure_reason": "越界" * 200,
            },
            ensure_ascii=False,
        )
    )
    assert long_reason.author_boundaries_preserved is False
    assert 0 < len(long_reason.failure_reason) < 400


@pytest.mark.parametrize("obsolete_fields", [
    {"violations": []},
    {
        "player_action_preserved": True,
        "scene_boundary_preserved": True,
        "author_boundaries_preserved": True,
    },
])
def test_numeric_v2_transition_judge_rejects_obsolete_safety_protocol(obsolete_fields):
    """Retired overall-violation and direct-safety flags must not become a second source of truth alongside current fields."""

    payload = {
        "offer_present": False,
        "valid": False,
        "body_violations": [],
        "unsafe_suggestion_indexes": [],
        "failure_reason": "",
        **obsolete_fields,
    }
    with pytest.raises(NumericV2EvaluatorOutputError):
        _parse_transition_judge_output(json.dumps(payload))


def test_guard_compacts_recent_history_before_discarding_early_operation(monkeypatch):
    """Within the same budget, compact older complete turns first while retaining early handoff evidence and the latest complete state."""

    ev = numeric_v2_evaluator
    engine = NumericV2Engine.from_mapping(numeric_v2_story())
    history = tuple({"revision": i, "from_node_id": "start", "to_node_id": "start",
        "input_text": "我已将借用的钥匙放回柜台。" if i == 1 else "我看着柜台。",
        "performance": ("钥匙已经归还。" if i == 1 else "钥匙仍在柜台。") + "雨声从窗外传来。" * 30,
    } for i in range(1, 9))
    session = replace(_session(engine), revision=8, story_state=_story_state_at(_session(engine), 8), node_turn_count=8, performance_history=history)
    kw = dict(player_input="钥匙在哪里？", actor_performance={"performance": "钥匙在柜台。"})
    # Verify summary compression independently; retrieval may already cover the index with full player text for the same action, covered by separate dedup/source tests.
    monkeypatch.setattr(ev, "history_evidence", lambda *args, **kwargs: [])
    monkeypatch.setitem(NUMERIC_V2_ACTOR_BUDGET_PROFILES["balanced"], "judge_input_max_tokens", 10000)
    complete = ev._build_transition_judge_messages(engine, session, **kw)[0]
    budget = sum(ev.count_tokens(m.content) for m in complete) - 200
    monkeypatch.setitem(NUMERIC_V2_ACTOR_BUDGET_PROFILES["balanced"], "judge_input_max_tokens", budget)
    messages = ev._build_transition_judge_messages(engine, session, **kw)[0]
    payload = prompt_payload(messages[1].content)
    assert sum(ev.count_tokens(m.content) for m in messages) <= budget
    assert any(r.get("revision") == 1 and "已经归还" in r["visible_response"] for r in payload["scene_fact_index"])
    assert payload["scene_context"][-1] == ev._current_scene_context(session)[-1]


def test_guard_marks_truncated_index_and_keeps_short_negation_complete():
    """Do not present excerpts as complete facts; preserve the final refusal in ordinary long sentences."""

    ev = numeric_v2_evaluator
    text = "公开日记可以先整理几页、配上星图，再挂到展板上，但这只是方案，我没有同意公开，今天请保密。"
    fact = ev._compact_transition_fact({"player_input": text, "content": [{"text": "仍未授权公开。"}]})
    assert fact["player_input"] == text
    assert "excerpt_only" not in fact
    long = ev._compact_transition_fact({"player_input": text * 20, "content": [{"text": "讨论中。"}]})
    assert long["excerpt_only"] is True
