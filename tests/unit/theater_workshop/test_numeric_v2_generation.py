from __future__ import annotations

from tests.utils.theater_prompt import prompt_payload
from services.theater_workshop.host import InProcessPackageGateway

from copy import deepcopy
import json

import pytest

from services.theater_workshop.sdk.generation.numeric_v2 import (
    _BRANCH_ENDING_PROMPT,
    _BRANCH_PATH_PROMPT,
    _SCENE_PROCESS_AUTHORING_RULE,
    _MAINLINE_PROMPT,
    _MAINLINE_CONTINUATION_PROMPT,
    _NODE_ENHANCEMENT_PROMPT,
    _validate_idea_outline,
    _pacing_diagnostics_for_outline,
    NumericV2GenerationError,
    NumericV2Generator,
)
from services.theater_workshop.sdk.generation.quality import (
    _ASSESSMENT_PROMPT,
    _NODE_OPTIMIZATION_PROMPT,
    QUALITY_DIMENSIONS,
    NumericV2QualityAssessor,
    QualityAssessmentError,
)
from services.theater_workshop.sdk.generation.facts import FACT_REVIEW_PROMPT
from services.theater_workshop.sdk.generation.runtime_rules import AUTHOR_KNOWLEDGE_RULE, PUBLIC_TEXT_RULE
from services.theater_workshop.sdk.numeric_v2 import NumericV2Compiler, scene_turn_budget
from .numeric_v2_fixture import numeric_v2_setup


def test_numeric_v2_workshop_prompts_do_not_embed_stress_story_terms():
    """Workshop generation, optimization, and scoring contracts describe general semantics, without hardcoding current stress-test scripts."""  # noqa: DOCSTRING_CJK

    prompts = (
        _MAINLINE_PROMPT,
        _MAINLINE_CONTINUATION_PROMPT,
        _NODE_ENHANCEMENT_PROMPT,
        _BRANCH_ENDING_PROMPT,
        _BRANCH_PATH_PROMPT,
        _NODE_OPTIMIZATION_PROMPT,
        _ASSESSMENT_PROMPT,
        FACT_REVIEW_PROMPT,
    )
    forbidden = (
        "零号日志", "00-Aoi", "医疗站", "地下信标室", "屏蔽走廊",
        "巡逻机", "横梁", "照片年份", "第二次救援",
        "委托书", "店铺关门", "店铺移动", "家务", "文化节", "雷雨夜",
        "回住处", "补签手续",
    )

    for prompt in prompts:
        for fragment in forbidden:
            assert fragment not in prompt


@pytest.mark.parametrize("prompt", [_MAINLINE_PROMPT, _MAINLINE_CONTINUATION_PROMPT], ids=["mainline", "continuation"])
def test_concrete_process_rule_covers_whole_outline_generation_and_continuation(prompt):
    assert prompt.count(_SCENE_PROCESS_AUTHORING_RULE) == 1
    assert prompt.endswith(_SCENE_PROCESS_AUTHORING_RULE)
    # Two-person enactment orientation applies to continuation, branches, and revision, not just the first mainline draft.
    assert "主线、支线及结局的关键互动优先由玩家与当前角色推进" in prompt
    assert "不默认把配角的连续问答、实际操作、评价或认可作为推进和收束的必要条件" in prompt
    assert "玩家的选择、行动和台词仍由玩家输入决定" in prompt
    assert "配角被直接询问时仍可简短回答、拒绝或说明未知" in prompt
    # Multiexit previews neither freeze routes nor require all candidate branches to finish first.
    assert "不要求把全部候选支线的调查都完成才离幕" in prompt
    assert "玩家接受时仍按最新数值确定路线" in prompt
    assert "各目标入口先兑现这项共同行动" in prompt
    # Exits explicitly identify known destinations/participants, preventing revisions from becoming unbounded investigation/escort tasks again.
    assert "谁同行及配角留在哪里" in prompt
    assert "兑现已公开的同一去向、时段及开始的活动" in prompt
    assert "单个出口不能写‘去A或去B’却只通往C" in prompt
    assert "不能在换幕后临时编造新路径" in prompt
    assert "不以含糊标识诱导另造设施或重复任务" in prompt
    # Reuse existing author fields for all three exit elements; generation/revision must not add optional material as departure prerequisites.
    assert "trigger_fact 只列离开真正必要的具体结果" in prompt
    assert "并安排在来源幕自然公开" in prompt
    assert "下一幕的操作、调查和角色选择不得反写为本幕离开的前提" in prompt
    # Plot turns require currently executable choices; device waiting cannot finish magically at transitions.
    assert "写角色此刻能公开并让玩家决定的移动、等候或协作安排" in prompt
    assert "玩家同意后再由桥段承接时间经过" in prompt
    # All writing entries share historical adaptation for continuous actions; refinement must not reintroduce act-splitting bans.
    assert "玩家提前明确实施后，运行时会承接结果" in prompt
    # Six generation/review entries share proactive-transition and unauthorized-counterexample rules.
    assert "主动要求进入已公开的下一地点、下一阶段" in prompt
    assert "询问、考虑或准备不算开始" in prompt
    # All shared writing entries distinguish conflicting input prerequisites from new actions beginning in the current state.
    assert "角色应自然提醒实际情况" in prompt
    assert "从当前状态实施的新可行动作仍正常承接" in prompt
    assert "不必再邀请、再确认一次" in prompt
    # Writing, continuation, and review preserve specific response objects without making dialogue templates mandatory tasks.
    assert "必要角色反应写清该角色回应哪项选择或结果，以及为什么在意" in prompt
    assert "不把示例台词固定为必说原文" in prompt
    # Every generation/review entry preserves causal/stage differences in reactions, without requiring every interaction to intensify relationships.
    assert "当前角色原先在意的具体事" in prompt
    assert "不能把本幕尚待发生的反应提前写成入幕事实" in prompt
    assert "不要求每幕改变立场" in prompt
    assert "ending.summary 承接变化的原因" in prompt
    assert "不为了制造变化强行和解、彻底改观或升温" in prompt
    # Ending openings, summaries, and state lines share one time point; state fields cannot secretly add player actions.
    assert "结束不等于散场，不默认玩家执行作者未写明的附加动作" in prompt
    # Refinement/scoring must not assign ordinary-turn tasks to endings with closed input.
    assert "结局目标只声明开场已经交付的环境事实" in prompt
    # The user explicitly places state after the opening; seven author entries must not shift it before opening or after the whole act.
    assert "开场演完、第一条玩家输入之前" in prompt
    assert "不能把 turn 目标的预期结果提前写入状态" in prompt
    assert "ordered_goals 按 timing 区分开场已交付与普通回合待演的内容" in prompt
    assert "明确归于开场已完成的结果，须与 opening_scene 实际展示或明确的前情、上游事实相容" in prompt
    # Seven entries must distinguish agreements from execution, preventing refinement/review from adding future actions as closure prerequisites.
    assert "本幕要交付达成约定还是实际执行" in prompt
    assert "不把未来执行列为本幕缺项" in prompt
    assert "不能只用同意方案代替完成" in prompt
    # All creative entries preserve the same completion subject/scope, never expanding a demonstration into everyone's completed experience.
    assert "一人示范不代替另一人的亲手操作" in prompt
    assert "出口和结局不得改写成所有参与者均已完成" in prompt
    assert "已授权且结果可确定的最后互动仍可同轮交付" in prompt
    # New generation/review retain historical adaptation contracts rather than demanding verbatim reenactment of source actions.
    assert "运行时会依据实际游玩历史改写桥段与开场措辞" in prompt
    assert "写清必须保留的时间、地点、必要结果和阶段边界" in prompt
    assert "不把再等一会儿、再确认一遍或追加告别作为必经步骤" in prompt
    # Seven generation/review entries preserve the same actor scope so later refinement cannot restore actorless hard boundaries.
    assert "每条限制写明主体、对象及受限行为或必要前提" in prompt
    assert "只限制口头表达时，不扩大为禁止行动反馈，也不约束其他角色" in prompt
    assert "禁止项须与本幕安排的事件及角色反应相容" in prompt
    assert "不新增玩家禁令或额外前提" in prompt
    assert "scene_boundaries 写空数组" in prompt
    assert "不得用‘不得结束本幕活动’" in prompt
    assert "key_prop_state_changes 记录本幕实际规划的出幕变化" in prompt
    assert "不能只留在 world.rules 或 intervention_capacity" in prompt
    assert "用主体、操作对象、行为和可观察结果表达剧情" in prompt
    assert "没有阻碍的互动也不必强加阻碍" in prompt
    assert "必要的工具、角色协作或玩家决定必须明确" in prompt
    assert "不要把抽象评价改写为必须反复操作、额外确认或增加失败次数" in prompt
    # Each entry distinguishes immediate feedback from real cross-stage opportunities, preventing review from turning rewards into transition proposals.
    assert "proposal 写进入下一阶段的具体邀请或机会" in prompt
    assert "并与下一幕实际开场相容" in prompt
    assert "不能单独冒充跨阶段提议" in prompt
    assert "本幕准备任务与未来见面分开提出" in prompt
    # All writing/review entries share the ending exception, preventing extra confirmation requirements during revision.
    assert "上述邀请要求适用于角色提出的普通换幕" in prompt
    assert "结局的 player_decision 可以为空" in prompt
    assert "结局仍需要玩家尚未作出的选择" in prompt
    # Continuation/review retain same-turn closure without adding confirmation or reenacting the final action in the ending.
    assert "可以在同一轮完成互动、角色回应并自然结束" in prompt
    assert "仅考虑或准备不算授权" in prompt
    assert "桥段与结局开场承接结果，不再重演同一动作" in prompt


def test_mainline_player_decision_example_matches_actionable_exit_rule():
    """Keep ordinary transition choices in the example; permit null only for final closure with no unresolved choice."""

    assert '"player_decision": "需新授权时填可执行选择；结果承接或最后一幕没有未决选择时填空字符串"' in _MAINLINE_PROMPT


def test_local_authoring_requests_leave_headroom_at_the_workshop_input_limit(monkeypatch):
    from types import SimpleNamespace
    from services.theater_workshop.host import NekoWorkshopModel
    from services.theater_workshop.sdk.numeric_v2_branch import NumericV2BranchService
    from utils import llm_client
    from utils.tokenize import count_tokens
    from .test_numeric_v2_branch import _character_state, _ending_goal, _path_result_from_context, branchable_project

    branch = NumericV2BranchService(token_counter=count_tokens)
    project = branchable_project()
    selection = {"mode": "recommend"}
    path = branch.prepare_path(project, source_node_id="main_1", endpoint_mode="existing_ending",
                               endpoint_node_id="ending_normal", direction="核对柜台记录。", length=1,
                               condition_selection=selection)
    ending = branch.prepare_ending(project, source_node_id="main_1", ending_direction="让两人核对最后一份记录再道别。",
                                   condition_selection=selection)
    path_output = _path_result_from_context(path["context"])
    path_output["scenes"][0]["completion_facts"] = [{
        "id": "checked", "description": "已核对柜台记录。", "value_type": "bool", "target_value": True, "visibility": "public",
    }]
    path_output["transitions"][1]["trigger_fact_ids"] = ["checked"]
    ending_output = {"condition_key": ending["condition_candidates"][0]["key"], "title": "道别", "summary": "记录已核对。",
                     "opening_scene": "柜台上摊着核对完的记录。", "ordered_goals": [_ending_goal("结局记录已核对。")],
                     "irreversible_facts": ["记录已经核对。"], "character_state": _character_state(),
                     "catgirl_situation": "她放心地道别。", "tone": "克制"}
    _, story, enhancement = _ending_enhancement_case()
    enhancement["character_state"]["continuity_from_previous"] = []
    outputs = iter((path_output, ending_output, enhancement))
    request_sizes = []

    class Client:
        def invoke(self, messages, **options):
            request_sizes.append(count_tokens(json.dumps(messages, ensure_ascii=False)))
            return SimpleNamespace(content=json.dumps(next(outputs), ensure_ascii=False), response_metadata={})

        def close(self):
            pass

    monkeypatch.setattr(llm_client, "create_chat_llm", lambda **options: Client())
    model = NekoWorkshopModel({"model": "fixture-model", "base_url": "https://example.invalid/v1", "max_input_tokens": 10_000})
    generator = NumericV2Generator(model, token_counter=count_tokens)
    generator.generate_branch_path(context=path["context"])
    generator.generate_branch_ending(context=ending["context"])
    generator.enhance_node(story=story, node_id=story["nodes"][0]["id"])
    assert len(request_sizes) == 3
    assert max(request_sizes) <= 8_000


def test_bundled_node_enhancement_requests_fit_workshop_input_budget():
    from pathlib import Path
    from utils.tokenize import count_tokens

    class Captured(Exception):
        pass

    def capture(messages, **_options):
        assert count_tokens(json.dumps(messages, ensure_ascii=False)) <= 10_000, (path.name, node["id"])
        raise Captured

    stories = sorted((Path(__file__).resolve().parents[3] / "assets" / "theater").glob("story_*.json"))
    assert stories
    generator = NumericV2Generator(capture, token_counter=count_tokens)
    for path in stories:
        story = json.loads(path.read_text(encoding="utf-8"))
        for node in story["nodes"]:
            with pytest.raises(Captured):
                generator.enhance_node(story=story, node_id=node["id"])


def test_enhancement_request_keeps_authored_props_at_10000_tokens():
    from pathlib import Path
    from utils.tokenize import count_tokens

    path = Path(__file__).resolve().parents[3] / "assets" / "theater" / "story_neon_rebuild_ea2e45dab7.json"
    story = json.loads(path.read_text(encoding="utf-8"))
    props = [{"id": "terminal", "name": "工作室终端", "purpose": "展示追踪来源和原型机归属，用于两人确认已经公开的内容。",
              "states": [{"node_id": "mainline_03", "owner": "environment", "state": "终端仍留在工作室主桌上，尚未读取其中的记录。"},
                         {"node_id": "mainline_05", "owner": "environment", "state": "追踪日志已在终端显示，屏幕内容可见，原设备没有交给任何一方。"},
                         {"node_id": "mainline_06", "owner": "environment", "state": "两人离开工作室后，终端仍留在原处。"}]},
             {"id": "kit", "name": "急救盒", "purpose": "说明有限的现场包扎能力和已使用的耗材，不能据此假设伤势已经消失。",
              "states": [{"node_id": "mainline_06", "owner": "environment", "state": "地铁站入口有一个薄铁盒，尚未检查是否能提供基础包扎。"},
                         {"node_id": "mainline_07", "owner": "environment", "state": "急救盒就在旧地铁站深处的桌面，取用情况仍由实际互动决定。"}]}]

    class Captured(Exception):
        pass

    def capture(messages, **_options):
        payload = prompt_payload(messages[1]["content"])
        assert payload["key_props"] == props
        assert count_tokens(json.dumps(messages, ensure_ascii=False)) <= 10_000
        assert messages[1]["content"].startswith("======以下为剧本工坊输入数据======\n")
        assert messages[1]["content"].endswith("\n======以上为剧本工坊输入数据======")
        raise Captured

    with pytest.raises(Captured):
        NumericV2Generator(capture, token_counter=count_tokens).enhance_node(
            story=story, node_id="mainline_07", key_props=props,
        )


def test_node_text_optimization_keeps_runtime_and_public_text_rules_without_whole_story_authoring():
    # 单节点文本修订不生成整包事实、关系弧或分支；已有文本权限与公开文案边界仍保留。
    assert _NODE_OPTIMIZATION_PROMPT.startswith(AUTHOR_KNOWLEDGE_RULE)
    assert _NODE_OPTIMIZATION_PROMPT.endswith(PUBLIC_TEXT_RULE)
    assert _SCENE_PROCESS_AUTHORING_RULE not in _NODE_OPTIMIZATION_PROMPT
    assert "不得改 goals 或 acting_contract" in _NODE_OPTIMIZATION_PROMPT
    assert "不得新增、删除或改指路线" in _NODE_OPTIMIZATION_PROMPT
    assert "只返回确实需要变更的允许字段" in _NODE_OPTIMIZATION_PROMPT


def _idea_outline(chapter_count: int = 4) -> dict:
    ceilings = ["guarded", "cooperative", "trusted", "intimate"]
    return {
        "world": {
            "background": "雨季小镇与保存旧信的花店。",
            "rules": ["旧信中的信息必须通过现实证据交叉确认。"],
            "core_mystery": "当年的分别是否源于一场被隐瞒的误会。",
            "core_conflict": "两人都想知道真相，却害怕再次被对方抛下。",
            "invitation": "雨还没停，旧站台那盏灯又亮了一下……要不要跟我过去看看？",
        },
        "story_protagonist": {
            "identity": "女主，守着花店和旧信的年轻女性。",
            "secret_or_wound": "她一直认为玩家当年不告而别。",
            "motivation": "确认玩家是否值得再次信任。",
        },
        "player_role": {
            "identity": "男主，多年后回乡处理旧屋的年轻男性。",
            "entry_reason": "整理旧物时发现与旧信有关的线索。",
            "intervention_capacity": "能够调查旧物、兑现承诺并决定是否留下。",
        },
        "relationship": "多年未联系、仍保留旧日误会的儿时邻居",
        "tone": ["克制", "温柔", "雨季怀旧"],
        "relationship_arc": {
            "opening_relationship": "多年未联系、仍保留旧日误会的儿时邻居",
            "long_term_direction": "通过核验旧信和兑现承诺逐步重建信任。",
            "stages": [
                {
                    "chapter_index": index + 1,
                    "stage_ceiling": ceilings[min(index, len(ceilings) - 1)],
                    "address_state": "introduced_in_scene" if index == 0 else "known_from_prior_scene",
                    "known_player_facts": [] if index == 0 else ["男主已经说明回乡原因"],
                    "allowed_behaviors": ["保持礼貌并核验事实"],
                    "forbidden_behaviors": ["把未来承诺当作已经兑现"],
                    "progress_opportunity": "女主展示旧信，提供核对当年事实的机会。",
                    "reset_reason": "",
                }
                for index in range(chapter_count)
            ],
        },
        "character_state_arc": {
            "stages": [
                {
                    "chapter_index": index + 1,
                    "catgirl_state": "女主身体状态正常，记得此前已经成立的调查事实。",
                    "player_state": "男主身体状态正常，尚未替他预设新的选择或行动。",
                    "environment_state": "环境保持雨季花店及其已建立的物品状态。",
                    "acting_contract": {
                        "cognition_state": "normal",
                        "memory_state": "available",
                        "self_reference_mode": "persona_allowed",
                        "persona_scope": "full",
                        "dialogue_policy": "required",
                        "assertable_self_facts": [],
                        "allowed_behaviors": ["核对已经展示的旧信"],
                        "forbidden_behaviors": ["虚构尚未发生的共同经历"],
                    },
                    "continuity_from_previous": [] if index == 0 else ["旧信仍由女主保管"],
                    "scene_boundaries": ["不得把女主展示旧信的职责转交给男主"],
                }
                for index in range(chapter_count)
            ],
            "ending_stage": {
                "catgirl_state": "女主保留已经核验的记忆，没有再次失忆或重新启动。",
                "player_state": "男主保留已经作出的选择，不替他追加结局后的承诺。",
                "environment_state": "环境延续雨停后已经整理完成的花店现场。",
                "acting_contract": {
                    "cognition_state": "normal",
                    "memory_state": "available",
                    "self_reference_mode": "persona_allowed",
                    "persona_scope": "full",
                    "dialogue_policy": "required",
                    "assertable_self_facts": [],
                    "allowed_behaviors": ["承接已经核验的旧信事实"],
                    "forbidden_behaviors": ["重新询问已经确认的身份"],
                },
                "continuity_from_previous": ["旧信的日期已经完成核验"],
                "scene_boundaries": ["不得把普通结局重新演成初次相遇"],
            },
        },
        "key_props": [{
            "id": "dated_old_letter",
            "name": "写有日期的旧信",
            "purpose": "核对当年离开时间与收信记录",
            "states": [{
                "chapter_index": 1,
                "owner": "catgirl",
                "state": "由女主保管，纸面日期可直接核验",
            }],
        }],
        "mainline_chapters": [
            {
                "title": f"第 {index + 1} 章",
                "narrative": "雨水沿着花店玻璃缓缓滑落，写有日期的旧信摊在桌面上。新的事实将改变两人对当年事件的理解，但尚未完成整章冲突。",
                "narrative_focus": "旧信上的日期正在把当年的误会引向一条可以核对的现实线索。",
                "expected_turns": 4,
                "opening_scene": "雨水沿着花店玻璃缓缓滑落，写有日期的旧信摊在桌面上。",
                "entry_bridge": "" if index == 0 else "雨声渐缓，花店阁楼的灯在下一次整点时亮起。",
                "transition_goal": "在核对当前记录后，自然引出下一份可交叉验证的证据。",
                "completion_facts": [{
                    "id": "letter_date_verified",
                    "description": "当前旧信的日期已经完成核对。",
                    "value_type": "bool",
                    "target_value": True,
                    "visibility": "public",
                }],
                "exit_plan": {
                    "trigger_fact": "当前旧信的日期已经完成核对。",
                    "trigger_fact_ids": ["letter_date_verified"],
                    "proposal_owner": "catgirl",
                    "proposal": "继续核对下一份收信记录。",
                    "player_decision": "是否现在继续核对。",
                    "fallback_offer": (
                        "下一份收信记录已经准备好了。要现在和我一起继续核对吗？"
                        if index < chapter_count - 1 else ""
                    ),
                    "accept_input": (
                        "（把下一份记录移到桌前）好，我们继续核对。"
                        if index < chapter_count - 1 else ""
                    ),
                    "preserve_facts": ["当年离开时间仍存在待解矛盾"],
                    "carry_props": ["dated_old_letter"],
                },
                "ordered_goals": [
                    {
                        "owner": "catgirl",
                        "delivery_type": "catgirl_action",
                        "description": "女主把写有日期的旧信原件放到桌面上。",
                        "evidence_mode": "semantic",
                        "anchors": [],
                        "sources": ["opening"],
                    }
                ],
                "catgirl_situation": "女主掌握旧信原件，既想核实真相，又担心再次被男主隐瞒。",
            }
            for index in range(chapter_count)
        ],
        "ending": {
            "type": "normal",
            "title": "带着理解分别",
            "summary": "真相部分揭开。",
            "opening_scene": "雨停后，摊开的旧信留在花店桌面，当年的误会已有了可核对的答案。",
            "entry_bridge": "最后一封旧信核验完毕，窗外持续多日的雨声终于停下。",
        },
    }


def _generation_setup() -> dict:
    setup = numeric_v2_setup()
    setup["brief"] = "玩家多年后回到雨季小镇，与守着一封旧信的猫娘重逢，两人必须解开当年的误会并决定未来。"
    return setup


def test_numeric_v2_generator_normalizes_profile_part_punctuation():
    assert NumericV2Generator._join_profile_parts(
        "男主，身份说明。",
        "进入原因。",
        "介入能力。",
    ) == "男主，身份说明。进入原因。介入能力。"


def test_legacy_continuation_repairs_overflow_in_its_own_chapters():
    outline = _idea_outline(9)
    for chapter in outline["mainline_chapters"]:
        chapter["completion_facts"] = [
            {"id": f"fact_{number}", "description": f"核对档案的第{number}项结果。", "value_type": "bool",
             "target_value": True, "visibility": "public"} for number in range(8)
        ]
        chapter["exit_plan"]["trigger_fact_ids"] = ["fact_0"]

    def model(messages, **options):
        request = prompt_payload(messages[1]["content"])
        assert options["operation"] == "numeric_v2_mainline_continuation"
        assert request["requested_paths"] == ["mainline_chapters[7]", "mainline_chapters[8]"]
        replacements = {}
        for index, maximum in ((7, 7), (8, 1)):
            chapter = deepcopy(outline["mainline_chapters"][index])
            chapter["completion_facts"] = chapter["completion_facts"][:maximum]
            replacements[f"mainline_chapters[{index}]"] = chapter
        return json.dumps({"replacements": replacements}, ensure_ascii=False)

    story = NumericV2Generator(model).generate(title="续写容量", setup={**_generation_setup(), "length_preset": "standard"},
                                              checkpoint={"candidate": outline})["story"]
    assert len(NumericV2Compiler(InProcessPackageGateway()).compile(story).story["fact_contract"]["facts"]) == 64


def test_numeric_v2_generator_rejects_exit_trigger_fact_not_declared_in_completion_facts():
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["exit_plan"]["trigger_fact_ids"] = [
        "missing_fact"
    ]

    issues = _validate_idea_outline(
        candidate,
        minimum=3,
        maximum=6,
        scene_expected_turns_target=8,
    )

    assert any(
        issue["code"] == "transition_trigger_fact_unknown"
        for issue in issues
    )


def test_numeric_v2_project_uses_only_exit_trigger_facts_for_completion_contract():
    generator = NumericV2Generator()
    outline = _idea_outline()
    outline["mainline_chapters"][0]["completion_facts"].append({
        "id": "optional_context_confirmed",
        "description": "一条可选背景已经被提及。",
        "value_type": "bool",
        "target_value": True,
        "visibility": "public",
    })
    outline["mainline_chapters"][0]["exit_plan"]["trigger_fact_ids"] = [
        "letter_date_verified"
    ]

    story = generator._project_story(
        title="清河晚风",
        original_idea="旧信",
        setup=numeric_v2_setup(),
        outline=outline,
        tone=["克制"],
    )

    first_node = story["nodes"][0]
    assert first_node["completion_contract"] == {
        "all": [{"key": "scene:mainline_01:letter_date_verified", "equals": True}]
    }
    assert first_node["route_gates"][0]["transition_contract"]["trigger_fact_ids"] == [
        "letter_date_verified"
    ]


def test_numeric_v2_generator_calls_model_once_for_mainline_and_one_normal_ending_only():
    generator = NumericV2Generator()
    calls: list[dict] = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps(_idea_outline(), ensure_ascii=False)

    generator.call_llm = fake_call
    setup = _generation_setup()
    result = generator.generate(title="清河晚风", setup=setup)

    assert len(calls) == 1
    assert calls[0]["max_retries"] == 1
    assert calls[0]["operation"] == "numeric_v2_mainline_generation"
    assert prompt_payload(calls[0]["messages"][1]["content"]) == {
        "core_idea": setup["brief"],
            "length": {
                "preset": "short",
                "mainline_chapter_min": 3,
                "mainline_chapter_max": 6,
                "scene_expected_turns_target": 8,
            },
    }
    story = result["story"]
    assert story["meta"]["author"] == "NEKO_Numeric_drama"
    # Preserve explicitly entered 100; default 50 is not a mandatory rewrite.
    assert story["metric_schema"]["trust"]["max"] == 100
    assert story["initial_state"]["metrics"] == {"trust": 20}
    assert [node["type"] for node in story["nodes"]].count("ending") == 1
    assert len([node for node in story["nodes"] if node["type"] != "ending"]) == 4
    assert all(
        node["min_turns"] == 3 and node["recommended_turns"] == 3
        for node in story["nodes"]
        if node["type"] != "ending"
    )
    prompt = calls[0]["messages"][0]["content"]
    assert "关系变化必须由共同经历、信息确认、边界协商或实际选择逐步支撑" in prompt
    assert "相邻章节只能推进一小级" in prompt
    assert "温柔、甜美、傲娇等是表达风格，不代表关系已经建立" in prompt
    assert "必须生成 relationship_arc 作为作者侧关系弧规划" in prompt
    assert "必须生成 character_state_arc 作为逐幕角色状态线" in prompt
    assert "long_term_direction 只供作者规划未来" in prompt
    assert story["endings"] == [{
        "id": "ending_normal",
        "title": "带着理解分别",
        "summary": "真相部分揭开。",
        "terminal": True,
    }]
    assert story["nodes"][0]["route_gates"][0]["conditions"] == {"all": []}
    assert story["intro"]["background"] == "雨季小镇与保存旧信的花店。"
    assert story["intro"]["invitation"] == "雨还没停，旧站台那盏灯又亮了一下……要不要跟我过去看看？"
    assert "世界规则：" not in story["intro"]["background"]
    assert "核心悬念：" not in story["intro"]["background"]
    assert "核心矛盾：" not in story["intro"]["background"]
    assert result["setup_updates"]["relationship"] == "多年未联系、仍保留旧日误会的儿时邻居"
    assert result["relationship_arc"]["stages"][0]["node_id"] == "mainline_01"
    assert result["character_state_arc"]["stages"][0]["node_id"] == "mainline_01"
    assert story["nodes"][0]["story_beat"]["acting_contract"] == {
        "cognition_state": "normal",
        "memory_state": "available",
        "self_reference_mode": "persona_allowed",
        "persona_scope": "full",
        "dialogue_policy": "required",
        "allowed_behaviors": ["核对已经展示的旧信"],
        "forbidden_behaviors": ["虚构尚未发生的共同经历"],
    }
    assert story["nodes"][0]["story_beat"]["narrative_focus"] == (
        "旧信上的日期正在把当年的误会引向一条可以核对的现实线索。"
        "待发生的关系契机（不代表已发生或必须升温）：女主展示旧信，提供核对当年事实的机会。"
    )
    assert result["pacing_diagnostics"]["status"] == "pass"
    assert story["nodes"][0]["story_beat"]["character_state"] == {
        "catgirl_state": "女主身体状态正常，记得此前已经成立的调查事实。",
        "player_state": "男主身体状态正常，尚未替他预设新的选择或行动。",
        "environment_state": "环境保持雨季花店及其已建立的物品状态。",
        "continuity_from_previous": [],
        "scene_boundaries": ["不得把女主展示旧信的职责转交给男主"],
    }
    assert "不得把女主展示旧信的职责转交给男主" in story["nodes"][0]["story_beat"]["must_not_happen"]
    assert "男主身体状态正常" in story["nodes"][0]["story_beat"]["catgirl_situation"]
    assert story["nodes"][0]["route_gates"][0]["transition_contract"]["must_preserve"] == [
        "当年离开时间仍存在待解矛盾",
        "关键道具“写有日期的旧信”[dated_old_letter]：用途为核对当年离开时间与收信记录。",
    ]
    assert story["nodes"][0]["story_beat"]["transition_goal"] == (
        "在核对当前记录后，自然引出下一份可交叉验证的证据。"
    )
    assert story["fact_contract"]["facts"]["scene:mainline_01:letter_date_verified"] == {
        "value_type": "bool",
        "visibility": "public",
        "description": "当前旧信的日期已经完成核对。",
    }
    assert story["nodes"][0]["completion_contract"] == {
        "all": [{"key": "scene:mainline_01:letter_date_verified", "equals": True}]
    }
    assert story["nodes"][0]["route_gates"][0]["transition_contract"]["reason"] == (
        "触发事实：当前旧信的日期已经完成核对；"
        "女主提出：继续核对下一份收信记录；"
        "仍由玩家决定：是否现在继续核对。"
    )
    assert story["nodes"][-1]["story_beat"]["acting_contract"]["memory_state"] == "available"
    assert story["nodes"][-1]["story_beat"]["character_state"]["continuity_from_previous"] == [
        "旧信的日期已经完成核验"
    ]
    assert "可能重新信任" not in story["catgirl_binding"]["role_overlay"]
    assert "在试探中重建信任" not in story["catgirl_binding"]["role_overlay"]
    assert story["catgirl_binding"]["role_overlay"].startswith(
        "开场关系上限：戒备；称呼未知，介绍后方可使用；已知男主：无。"
    )
    assert "整理旧物时发现" not in story["intro"]["player_identity"]
    assert "能够调查旧物" not in story["intro"]["player_identity"]
    assert "确认玩家是否值得" not in story["intro"]["catgirl_identity"]
    prompt = calls[0]["messages"][0]["content"]
    assert "不生成支线" in prompt
    assert "不生成数值" in prompt
    assert "只生成一个 normal 结局" in prompt
    assert "不预设性别" in prompt
    assert "剧情主角必须是女性" not in prompt and "玩家角色必须是男性" not in prompt
    assert "两种身份沿用程序校验提示的固定角色槽位开头" in prompt
    assert "女主" not in prompt and "男主" not in prompt
    assert "只把会影响剧情的关键道具写入 key_props" in prompt
    assert "world.background 是直接展示给玩家的“前情提要”" in prompt
    assert "凡是在这段可见正文中指代玩家，一律使用第二人称“你”" in prompt
    assert "第一章必须从玩家尚未进行任何输入的状态开始" in prompt
    assert "不能提前写入第一章才会交付或由玩家决定的结果" in prompt
    assert "narrative 是作者侧梗概" in prompt
    assert "该句会直接作为换幕起始画面" not in prompt
    assert "不得替玩家说出台词、作出选择、完成关键行动" in prompt
    assert "opening_scene 和 entry_bridge 都不能新增玩家的主动行为" in prompt
    assert "每章必须给出 opening_scene、entry_bridge、narrative_focus、expected_turns、transition_goal、completion_facts、exit_plan" in prompt
    assert "narrative_focus 只写一句当前最值得继续发展的因果或互动方向" in prompt
    assert "expected_turns 是作者对本幕从开场到自然离幕的大致普通回合数估计" in prompt
    assert "不得把 narrative、ordered_goals 或 exit_plan 中的预期内容写成已经完成" in prompt
    assert "没有这类道具时写空数组" in prompt
    assert "exit_plan.carry_props 只能引用这些 id" in prompt
    assert "fallback_offer 必须是一条可直接展示的完整角色文案" in prompt
    assert "trigger_fact_ids 必须逐项引用本幕 completion_facts" in prompt
    assert "每项只表达一个原子交付" in prompt
    assert "catgirl_action 的锚点必须是可直接放入括号动作块" in prompt
    assert "catgirl_dialogue、catgirl_action、environment_fact、player_action 和 shared_agreement 默认使用 semantic" in prompt
    assert "只有 core_idea 明确要求某段不可改写文本必须逐字出现时" in prompt
    assert "不要用“确立基调”“加深关系”等抽象主题充当目标" in prompt
    assert "输入的 cast_names 是生成时的真实姓名快照" in prompt
    assert "N.E.K.O 开演时仍按当时的名字适配" in prompt
    assert "显式填写 owner、delivery_type、evidence_mode、anchors、sources、timing" in prompt
    assert "fallback_player_inputs" not in prompt
    assert "dialogue_policy_after" in prompt
    assert "需要玩家决定时使用 owner=player 或 shared" in prompt
    assert "9月17日的旧信" not in prompt
    assert "可核对的实际值必须直接写进 description" in prompt
    assert "指代玩家时必须使用第二人称“你”" in prompt
    assert "不能让演绎模型临时编造" in prompt
    assert "实际可见或可听的内容" in prompt
    assert "每项只写一个原子交付" in _NODE_ENHANCEMENT_PROMPT
    assert "默认使用 semantic 且 anchors 为空" in _NODE_ENHANCEMENT_PROMPT
    assert "默认使用 semantic 且 anchors 为空" in _MAINLINE_CONTINUATION_PROMPT
    assert "opening_scene 或 entry_bridge" in _MAINLINE_CONTINUATION_PROMPT
    assert "只能把玩家行动留给普通回合" in _NODE_ENHANCEMENT_PROMPT
    assert "不得让 N.E.K.O 临时编造神秘人" in _NODE_ENHANCEMENT_PROMPT
    assert "guarded 不得出现依赖、拥抱、牵手或亲密结论" in _MAINLINE_CONTINUATION_PROMPT
    assert "不能把温柔、甜美或傲娇等表达风格写成突然建立" in _NODE_ENHANCEMENT_PROMPT
    assert "支线沿用 global.intro 中的明确姓名及角色归属" in _BRANCH_PATH_PROMPT
    assert "不把当前设备的新名字混入既有作者项目" in _BRANCH_PATH_PROMPT
    assert "不能留下让 N.E.K.O 演绎时临时编造的空白" in _BRANCH_PATH_PROMPT
    assert "默认使用 semantic 且 anchors 为空" in _BRANCH_PATH_PROMPT
    assert "exact anchors 指代玩家时必须使用最终可见的第二人称“你”" in _BRANCH_PATH_PROMPT
    assert "多个必须全部成立的条件、数量、期限或范围" in _BRANCH_PATH_PROMPT
    assert "不新增未经授权的玩家身体行动" in _BRANCH_PATH_PROMPT
    assert "触发状态只在上限内改变距离" in _BRANCH_PATH_PROMPT
    assert "回接时遵守目标的关系上限和认知范围" in _BRANCH_PATH_PROMPT
    assert "不证明目标已经完成" in _BRANCH_PATH_PROMPT
    assert "不能要求重做或用泛化同意" in _BRANCH_PATH_PROMPT
    assert '"fallback_offer": "需新授权的普通路线的具体角色邀请' in _BRANCH_PATH_PROMPT
    assert '"accept_input": "需新授权时玩家明确接受同一具体安排的一句话' in _BRANCH_PATH_PROMPT
    assert "不得只给抽象结论" in _BRANCH_PATH_PROMPT
    assert "expected_turns 为 3—120 的普通回合软估计" in _BRANCH_PATH_PROMPT
    # The author confirmed facts before literature: move timing checks into the fact stage, whose report feeds literature.
    assert "按路线的实际 source/target" in FACT_REVIEW_PROMPT
    assert "fact_review 是完整事实报告" in _ASSESSMENT_PROMPT
    assert "对每个非结局章节额外核对一条转场因果链" not in _ASSESSMENT_PROMPT
    assert "不得重新核对或推翻 fact_review" in _ASSESSMENT_PROMPT
    assert "fact_issue_ids引用事实报告已有issue_id" in _ASSESSMENT_PROMPT
    assert "路线可辨识性" in _ASSESSMENT_PROMPT
    assert "不能只靠隐藏数值暗中分流" in _ASSESSMENT_PROMPT
    assert "relationship_effect 标成 none" in _ASSESSMENT_PROMPT
    assert "证据可演性" in _ASSESSMENT_PROMPT
    assert story["meta"]["contract_version"] == "v2.2"
    assert story["initial_state"]["player_address_known"] is False
    assert story["nodes"][0]["story_beat"]["goals"][0]["delivery"] == {
        "type": "catgirl_action",
        "output_field": "performance_action",
        "source_ids": ["opening.mainline_01"],
        "timing": "turn",
    }
    assert story["nodes"][0]["story_beat"]["goals"][0]["evidence"] == {
        "mode": "semantic",
        "anchors": [],
    }
    assert story["nodes"][-1]["story_beat"]["goals"][0]["evidence"] == {
        "mode": "semantic",
        "anchors": [],
    }
    assert story["nodes"][0]["story_beat"]["catgirl_situation"] == (
        "女主身体状态正常，记得此前已经成立的调查事实。"
        "男主身体状态正常，尚未替他预设新的选择或行动。"
        "环境保持雨季花店及其已建立的物品状态。"
        "女主掌握旧信原件，既想核实真相，又担心再次被男主隐瞒。"
        "关系上限：戒备；称呼未知，介绍后方可使用；"
        # Props retain only fixed information; receipt and other lifecycle plans no longer enter act-entry state.
        "已知男主：无；禁止：把未来承诺当作已经兑现。\n"
        "道具资料（仅定义用途，不表示已取得或操作完成）："
        "关键道具“写有日期的旧信”[dated_old_letter]：用途为核对当年离开时间与收信记录。"
    )


def test_numeric_v2_generator_does_not_publish_planned_prop_change_as_entry_state():
    """Planned chapter-end signing or ownership changes must not overwrite the player's undecided opening state."""

    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["key_props"][0]["states"][0].update(
        owner="player", state="玩家完成签收，旧信已交给玩家保管"
    )
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    result = generator.generate(title="清河晚风", setup=_generation_setup())

    beat = result["story"]["nodes"][0]["story_beat"]
    assert "玩家完成签收" not in beat["catgirl_situation"]
    # Tense repairs must retain receipt-independent names/purposes, or Actor guesses prop capabilities again.
    assert "写有日期的旧信" in beat["catgirl_situation"]
    assert "核对当年离开时间与收信记录" in beat["catgirl_situation"]
    assert "尚未替他预设新的选择或行动" in beat["catgirl_situation"]
    assert beat["opening_scene"] == candidate["mainline_chapters"][0]["opening_scene"]
    # Keep author plans author-side; never automatically promote them to permanent cross-act facts.
    assert result["key_props"][0]["states"][0]["state"] == "玩家完成签收，旧信已交给玩家保管"
    assert not any("玩家完成签收" in item for item in
                   result["story"]["nodes"][0]["route_gates"][0]["transition_contract"]["must_preserve"])


def test_numeric_v2_generator_projects_multiple_atomic_mainline_events():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"] = [
        {
            "owner": "catgirl", "delivery_type": "catgirl_action",
            "description": "女主把旧信原件放到桌面上。", "evidence_mode": "exact",
            "anchors": ["旧信原件", "放到桌面"], "sources": ["opening"],
        },
        {
            "owner": "catgirl", "delivery_type": "catgirl_dialogue",
            "description": "女主说明旧信是在花店阁楼找到的。", "evidence_mode": "exact",
            "anchors": ["花店阁楼"], "sources": ["previous_goal"],
        },
        {
            "owner": "environment", "delivery_type": "environment_fact",
            "description": "环境让信封背面的寄出日期显露出来。", "evidence_mode": "exact",
            "anchors": ["寄出日期"], "sources": ["previous_goal"],
        },
    ]
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    result = generator.generate(title="清河晚风", setup=_generation_setup())

    goals = result["story"]["nodes"][0]["story_beat"]["goals"]
    assert [goal["owner"] for goal in goals] == ["catgirl", "catgirl", "environment"]
    assert goals[1]["delivery"]["source_ids"] == ["goal.mainline_01_goal_01"]
    assert result["story"]["nodes"][0]["min_turns"] == 3
    assert result["story"]["nodes"][0]["recommended_turns"] == 3


@pytest.mark.parametrize(
    ("turn_goal_count", "expected"),
    [
        (0, (3, 3)),
        (1, (3, 3)),
        (2, (3, 3)),
        (3, (3, 3)),
        (4, (3, 3)),
        (6, (3, 3)),
    ],
)
def test_scene_turn_budget_uses_compact_complexity_bands(turn_goal_count, expected):
    goals = [
        {"timing": "turn", "description": f"目标 {index}"}
        for index in range(turn_goal_count)
    ]

    assert scene_turn_budget(goals) == expected


def test_scene_turn_budget_keeps_runtime_recommendation_at_three_for_long_author_estimates():
    # expected_turns serves author pacing diagnostics only, without extending Runtime recommendation turns.
    assert scene_turn_budget([], 6) == (3, 3)
    assert scene_turn_budget([], 120) == (3, 3)


def test_mainline_pacing_diagnostics_warns_when_player_exit_action_is_missing():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["exit_plan"]["player_decision"] = ""

    diagnostics = _pacing_diagnostics_for_outline(candidate)

    scene = diagnostics["scenes"][0]
    assert diagnostics["status"] == "warning"
    assert scene["natural_exit"]["available"] is False
    assert "scene_natural_exit_player_action_missing" in scene["warning_codes"]


def test_mainline_final_natural_ending_allows_no_extra_decision():
    # Final closure is not missing player action; adjacent cases still check/report empty decisions in ordinary acts.
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][-1]["exit_plan"]["player_decision"] = ""
    diagnostics = _pacing_diagnostics_for_outline(candidate)
    assert diagnostics["status"] == "pass"
    assert diagnostics["scenes"][-1]["natural_exit"]["available"] is True
    assert not _validate_idea_outline(candidate, minimum=4, maximum=6)


def test_mainline_completion_continuation_disallows_a_second_invitation():
    candidate = _idea_outline(chapter_count=4)
    exit_plan = candidate["mainline_chapters"][0]["exit_plan"]
    exit_plan.update(advance_on_completion=True, player_decision="", fallback_offer="", accept_input="")
    assert not _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert _pacing_diagnostics_for_outline(candidate)["scenes"][0]["natural_exit"]["available"]
    exit_plan["fallback_offer"] = "我们现在再做一次吗？"
    assert any(issue["code"] == "transition_completion_advance_invalid"
               for issue in _validate_idea_outline(candidate, minimum=4, maximum=6))


@pytest.mark.parametrize("offer,invalid", [
    ("门外的喧闹声迫使你立刻动身。", True),
    ("门外的喧闹声越来越近，你愿意跟我一起换个地方吗？", False),
])
def test_author_pressure_does_not_qualify_as_a_fallback_offer(offer, invalid):
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["exit_plan"]["fallback_offer"] = offer
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert any(issue["code"] == "transition_fallback_offer_pressure_only" for issue in issues) is invalid


def test_author_exit_requires_separate_words_for_the_invitation_and_player_acceptance():
    candidate = _idea_outline(chapter_count=4)
    exit_plan = candidate["mainline_chapters"][0]["exit_plan"]
    exit_plan.update(fallback_offer="现在一起去核对材料吗？", accept_input="现在一起去核对材料吗。")
    assert any(issue["code"] == "transition_offer_repeats_as_accept_input"
               for issue in _validate_idea_outline(candidate, minimum=4, maximum=6))
    exit_plan["accept_input"] = "好，我现在和你去核对材料。"
    assert not _validate_idea_outline(candidate, minimum=4, maximum=6)


@pytest.mark.parametrize("opening,invalid", [
    ("访客走到设备前（或坐在等待区）。", True),
    ("访客说：“我们到设备前（或者先在这里等）。”", False),
    ("访客走到设备前，停了片刻（或许在辨认提示）。", False),
])
def test_public_opening_rejects_parenthetical_draft_alternatives(opening, invalid):
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][1]["opening_scene"] = opening
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert any(issue["code"] == "public_opening_unresolved_alternative" for issue in issues) is invalid


def test_public_entry_state_rejects_parenthetical_draft_alternative():
    candidate = _idea_outline(chapter_count=4)
    stage = candidate["character_state_arc"]["stages"][1]
    stage["environment_state"] = "环境在入口处（或已经移入操作区）。"
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert any(issue["code"] == "public_opening_unresolved_alternative"
               and issue["path"] == "character_state_arc.stages[1].environment_state" for issue in issues)


def test_explicit_deferral_is_not_an_author_completion_target_for_a_choice():
    candidate = _idea_outline(chapter_count=4)
    fact = candidate["mainline_chapters"][0]["completion_facts"][0]
    fact["description"] = "玩家明确选择方案之一，或明确提出暂缓讨论。"
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert any(issue["code"] == "completion_decision_includes_deferral" for issue in issues)


def test_mainline_pacing_diagnostics_rejects_observer_only_exit_description():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["exit_plan"]["player_decision"] = "无，仅作为观察者见证结局"

    diagnostics = _pacing_diagnostics_for_outline(candidate)

    scene = diagnostics["scenes"][0]
    assert scene["natural_exit"]["available"] is False
    assert "scene_natural_exit_player_action_not_actionable" in scene["warning_codes"]


def test_mainline_outline_validation_flags_observer_only_exit_description():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["exit_plan"]["player_decision"] = "仅作为观察者见证结局"

    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)

    assert any(
        issue["code"] == "transition_player_decision_not_actionable"
        for issue in issues
    )


def test_mainline_outline_validation_requests_short_scene_rewrite_when_over_target():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["expected_turns"] = 10

    issues = _validate_idea_outline(
        candidate,
        minimum=4,
        maximum=6,
        scene_expected_turns_target=8,
    )

    assert any(
        issue["code"] == "scene_expected_turns_exceed_target"
        and issue["path"] == "mainline_chapters[0]"
        for issue in issues
    )


def test_mainline_pacing_diagnostics_warns_when_estimate_exceeds_eight_turns():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["ordered_goals"] = [
        {"timing": "turn", "description": f"第 {index + 1} 个普通回合交付"}
        for index in range(8)
    ]

    diagnostics = _pacing_diagnostics_for_outline(candidate)

    scene = diagnostics["scenes"][0]
    assert scene["estimated_turns"] == 9
    assert "scene_expected_turns_exceed_8" in scene["warning_codes"]


def test_mainline_pacing_diagnostics_uses_declared_turn_estimate_and_warns_over_forty():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0]["expected_turns"] = 41

    diagnostics = _pacing_diagnostics_for_outline(candidate)

    scene = diagnostics["scenes"][0]
    assert scene["expected_turns"] == 41
    assert scene["estimated_turns"] == 41
    assert "scene_expected_turns_exceed_8" in scene["warning_codes"]
    assert "scene_expected_turns_exceed_40" in scene["warning_codes"]


def test_mainline_pacing_diagnostics_marks_missing_turn_estimate_instead_of_guessing():
    candidate = _idea_outline(chapter_count=4)
    candidate["mainline_chapters"][0].pop("expected_turns")

    diagnostics = _pacing_diagnostics_for_outline(candidate)

    scene = diagnostics["scenes"][0]
    assert scene["expected_turns"] is None
    assert "scene_expected_turns_unknown" in scene["warning_codes"]


@pytest.mark.parametrize(
    ("owner", "delivery_type", "description", "sources", "output_field"),
    [
        ("catgirl", "catgirl_dialogue", "女主自然说明旧信来自阁楼。", ["opening"], "performance_dialogue"),
        ("catgirl", "catgirl_action", "女主自然地把旧信转向男主。", ["opening"], "performance_action"),
        ("environment", "environment_fact", "环境显露信封背面的寄出日期。", ["opening"], "scene_update"),
        ("player", "player_action", "男主说明愿意继续核对旧信。", ["player_input"], "player_input"),
    ],
)
def test_numeric_v2_generator_allows_semantic_evidence_for_typed_outputs(
    owner,
    delivery_type,
    description,
    sources,
    output_field,
):
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0] = {
        "owner": owner,
        "delivery_type": delivery_type,
        "description": description,
        "evidence_mode": "semantic",
        "anchors": [],
        "sources": sources,
    }
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    goal = generator.generate(title="自然语义目标", setup=_generation_setup())["story"]["nodes"][0]["story_beat"]["goals"][0]

    assert goal["evidence"] == {"mode": "semantic", "anchors": []}
    assert goal["delivery"]["type"] == delivery_type
    assert goal["delivery"]["output_field"] == output_field


def test_numeric_v2_generator_rejects_character_state_arc_with_swapped_subjects():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["character_state_arc"]["stages"][1]["player_state"] = "女主正在发热并需要服药。"
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="状态主体不可倒置", setup=_generation_setup())

    assert "character_state_player_subject_invalid" in {
        issue["code"] for issue in caught.value.issues
    }


@pytest.mark.parametrize("boundary", ["避免把女主展示旧信的职责转交给男主", "角色互动应聚焦于情感共鸣"])
def test_numeric_v2_generator_matches_native_boundary_contract(boundary):
    from services.theater.numeric_v2 import NumericV2Compiler as NativeCompiler, NumericV2CompileError

    candidate = _idea_outline()
    candidate["character_state_arc"]["stages"][0]["scene_boundaries"] = [boundary]
    issues = _validate_idea_outline(candidate, minimum=3, maximum=6)
    assert any(issue["code"] == "character_state_boundary_polarity_invalid"
               and issue["path"] == "character_state_arc.stages[0].scene_boundaries[0]" for issue in issues)
    story = NumericV2Generator()._generation_result(title="边界合同一致", normalized_idea=_generation_setup()["brief"],
        normalized_setup=_generation_setup(), candidate=candidate)["story"]
    with pytest.raises(NumericV2CompileError) as caught:
        NativeCompiler().compile_v2_2(story)
    assert any(issue.code == "character_state_boundary_polarity_invalid"
               and issue.path == "nodes[0].story_beat.character_state.scene_boundaries[0]" for issue in caught.value.issues)


def test_numeric_v2_generator_projects_explicit_fresh_boot_state_only_where_declared():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    stage = candidate["character_state_arc"]["stages"][0]
    stage["catgirl_state"] = "女主刚刚首次启动，只知道视觉校准已经完成。"
    stage["acting_contract"].update({
        "cognition_state": "fresh_boot",
        "memory_state": "empty",
        "self_reference_mode": "system_neutral",
        "persona_scope": "style_only",
        "assertable_self_facts": ["视觉校准已经完成"],
        "forbidden_behaviors": ["使用角色卡自称", "虚构旧记忆"],
    })
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="首次启动", setup=_generation_setup())["story"]

    assert story["nodes"][0]["story_beat"]["acting_contract"]["cognition_state"] == "fresh_boot"
    assert story["nodes"][1]["story_beat"]["acting_contract"]["cognition_state"] == "normal"


def test_numeric_v2_generator_accepts_player_goal_without_generated_fallback_input():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0] = {
        "owner": "player",
        "delivery_type": "player_action",
        "description": "男主明确说明愿意继续核对旧信。",
        "evidence_mode": "exact",
        "anchors": ["愿意继续核对"],
        "sources": ["player_input"],
    }
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="玩家自由推进", setup=_generation_setup())["story"]

    delivery = story["nodes"][0]["story_beat"]["goals"][0]["delivery"]
    assert delivery["output_field"] == "player_input"
    assert "fallback_player_inputs" not in delivery


def test_numeric_v2_generator_does_not_regex_rewrite_visible_background():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["world"]["background"] = "晨雾中，女主死死盯着玩家手中的修复工具。"
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = fake_call
    result = generator.generate(title="清河晚风", setup=_generation_setup())

    assert result["story"]["intro"]["background"] == candidate["world"]["background"]
    assert calls == 1


def test_numeric_v2_generator_rejects_relationship_arc_that_skips_stages():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["relationship_arc"]["stages"][1]["stage_ceiling"] = "intimate"
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="清河晚风", setup=_generation_setup())

    assert any(
        issue["code"] == "relationship_arc_stage_jump"
        for issue in caught.value.issues
    )


def test_numeric_v2_generator_rejects_only_explicit_opening_knowledge_leak():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["relationship"] = "女主醒来后绝对依赖男主，把他视为唯一安全源。"
    candidate["relationship_arc"]["opening_relationship"] = candidate["relationship"]
    candidate["relationship_arc"]["stages"][0]["known_player_facts"] = ["男主是修理工"]
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="清河晚风", setup=_generation_setup())

    codes = {issue["code"] for issue in caught.value.issues}
    assert "relationship_arc_opening_knowledge_leak" in codes


def test_numeric_v2_generator_allows_explicit_relationship_reset_after_memory_loss():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][-1]["catgirl_situation"] = "女主记忆完全清空，不认识男主。"
    reset_stage = candidate["relationship_arc"]["stages"][-1]
    reset_stage.update({
        "stage_ceiling": "stranger",
        "address_state": "introduced_in_scene",
        "known_player_facts": [],
        "reset_reason": "女主记忆归零",
    })
    state_stage = candidate["character_state_arc"]["stages"][-1]
    state_stage["catgirl_state"] = "女主记忆已经归零，只能确认当前视觉输入。"
    state_stage["acting_contract"].update({
        "cognition_state": "fresh_boot",
        "memory_state": "empty",
        "self_reference_mode": "system_neutral",
        "persona_scope": "style_only",
        "assertable_self_facts": ["当前视觉输入可用"],
    })
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    result = generator.generate(title="清河晚风", setup=_generation_setup())

    assert "关系上限：陌生" in result["story"]["nodes"][3]["story_beat"]["catgirl_situation"]


def test_numeric_v2_generator_does_not_regex_classify_opening_relationship_wording():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["world"]["background"] = "维修台指示灯转绿，女主即将睁开电子眼。"
    candidate["relationship"] = "救助者与受助者，初建的共生关系。"
    candidate["relationship_arc"]["opening_relationship"] = candidate["relationship"]
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    result = generator.generate(title="清河晚风", setup=_generation_setup())

    assert result["setup_updates"]["relationship"] == candidate["relationship"]


def test_numeric_v2_generator_does_not_regex_classify_chapter_relationship_wording():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][1]["narrative"] += "两人的关系达到前所未有的亲密。"
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="清河晚风", setup=_generation_setup())["story"]

    assert story["nodes"][1]["story_beat"]["summary"].endswith("前所未有的亲密。")


def test_numeric_v2_generator_saves_checkpoint_after_three_incomplete_attempts():
    generator = NumericV2Generator()
    calls = 0

    def fake_call(_messages, **_kwargs):
        nonlocal calls
        calls += 1
        # Three acts form a valid short story; two remain insufficient, verifying preservation of failed candidates and revision counts.
        return json.dumps(_idea_outline(chapter_count=2), ensure_ascii=False)

    generator.call_llm = fake_call
    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="清河晚风", setup=_generation_setup())

    assert calls == 3
    assert caught.value.code == "invalid_mainline_generation"
    assert "mainline_chapters" in {issue["path"] for issue in caught.value.issues}
    assert caught.value.attempts == 3
    assert caught.value.checkpoint["candidate"]["mainline_chapters"] == _idea_outline(chapter_count=2)["mainline_chapters"]


def test_numeric_v2_generator_rejects_swapped_runtime_roles_without_retry():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["story_protagonist"]["identity"] = "陆晨，木艺坊的年轻男性。"
    candidate["player_role"]["identity"] = "苏晓眠，经营甜品店的年轻女性。"
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="角色不可交换", setup=_generation_setup())

    assert caught.value.code == "invalid_mainline_generation"
    assert {issue["code"] for issue in caught.value.issues} == {
        "catgirl_role_marker_required",
        "player_role_marker_required",
    }


def test_numeric_v2_generator_rejects_player_owned_scene_goal_without_retry():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0]["owner"] = "player"
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = fake_call

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="玩家行动不可预写", setup=_generation_setup())

    assert calls == 3
    assert caught.value.code == "invalid_mainline_generation"
    assert {issue["code"] for issue in caught.value.issues} == {
        "goal_delivery_owner_mismatch",
        "player_goal_source_required",
    }


def test_numeric_v2_generator_continues_only_invalid_paths_after_initial_outline():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0]["owner"] = "player"
    calls = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        if len(calls) == 1:
            return json.dumps(candidate, ensure_ascii=False)
        model_input = prompt_payload(messages[1]["content"])
        assert model_input["requested_paths"] == [
            "mainline_chapters[0].ordered_goals[0].owner",
            "mainline_chapters[0].ordered_goals[0].sources",
        ]
        return json.dumps({
            "replacements": {
                "mainline_chapters[0].ordered_goals[0].owner": "catgirl",
                "mainline_chapters[0].ordered_goals[0].sources": ["opening"],
            },
        }, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(title="局部续写", setup=_generation_setup())["story"]

    assert len(calls) == 2
    assert calls[0]["operation"] == "numeric_v2_mainline_generation"
    assert calls[1]["operation"] == "numeric_v2_mainline_continuation"
    assert story["nodes"][0]["story_beat"]["goals"][0]["owner"] == "catgirl"
    assert story["nodes"][1]["story_beat"]["summary"] == _idea_outline()["mainline_chapters"][1]["narrative"]


@pytest.mark.parametrize("kind", ["opening", "situation", "ending_opening", "ending_situation"])
@pytest.mark.parametrize("tokens", [384, 385])
def test_mainline_projected_prompt_budget_matches_native_compiler(kind, tokens):
    from services.theater.numeric_v2 import (
        MAX_ACTOR_PROMPT_FIELD_TOKENS, NumericV2CompileError,
        NumericV2Compiler as NativeCompiler,
    )
    from utils.tokenize import count_tokens

    assert MAX_ACTOR_PROMPT_FIELD_TOKENS == 384
    candidate = _idea_outline()
    original = deepcopy(candidate)
    is_ending = kind.startswith("ending_")
    index = len(candidate["mainline_chapters"]) if is_ending else 0
    source = candidate["ending"] if is_ending else candidate["mainline_chapters"][0]
    field = "opening_scene" if kind.endswith("opening") else "catgirl_situation"
    source_field = "summary" if kind == "ending_situation" else field
    prefix = "ending" if is_ending else "mainline_chapters[0]"
    generator = NumericV2Generator()

    def project():
        return generator._project_story(title="预算边界", original_idea="旧信", setup=_generation_setup(),
                                        outline=candidate, tone=["克制"])

    # Reach the exact final-field boundary, including fixed labels and other
    # source fields; each individual source can still be shorter than the cap.
    while count_tokens(project()["nodes"][index]["story_beat"][field]) < tokens:
        source[source_field] += " a"
    story = project()
    assert count_tokens(story["nodes"][index]["story_beat"][field]) == tokens
    before_validation = deepcopy(candidate)
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert candidate == before_validation
    assert not _validate_idea_outline(candidate, minimum=4, maximum=6)
    if tokens == 384:
        assert not issues
        NativeCompiler().compile_v2_2(story)
    else:
        assert issues and {issue["code"] for issue in issues} == {"projected_prompt_field_too_large"}
        assert f"{prefix}.{source_field}" in {issue["path"] for issue in issues}
        assert all("384" in issue["message"] for issue in issues)
        with pytest.raises(NumericV2CompileError) as caught:
            NativeCompiler().compile_v2_2(story)
        assert any(issue.code == "actor_prompt_field_too_large"
                   and issue.path == f"nodes[{index}].story_beat.{field}" for issue in caught.value.issues)
        if field == "catgirl_situation":
            state = "character_state_arc.ending_stage" if is_ending else "character_state_arc.stages[0]"
            assert {f"{state}.{part}" for part in ("catgirl_state", "player_state", "environment_state")}.issubset(
                {issue["path"] for issue in issues})
    assert candidate["mainline_chapters"][1] == original["mainline_chapters"][1]


def test_mainline_reuses_continuation_for_projected_budget_without_dropping_contracts():
    from utils.tokenize import count_tokens

    candidate, repaired = _idea_outline(), _idea_outline()
    for outline in (candidate, repaired):
        outline["relationship_arc"]["stages"][0]["forbidden_behaviors"] = ["不直接亲密", "不预写承诺", "保留未参与拼接的约束"]
    candidate["mainline_chapters"][0]["opening_scene"] += " a" * 400
    # Neither contributor is independently over budget; their final assembly is.
    candidate["mainline_chapters"][0]["catgirl_situation"] += " a" * 150
    candidate["key_props"][0]["purpose"] += " a" * 150
    assert count_tokens(candidate["mainline_chapters"][0]["catgirl_situation"]) < 384
    assert count_tokens(candidate["key_props"][0]["purpose"]) < 384
    calls = []
    generator = NumericV2Generator(token_counter=count_tokens)

    def fake_call(messages, **options):
        calls.append(options)
        if len(calls) == 1:
            return json.dumps(candidate, ensure_ascii=False)
        request = prompt_payload(messages[1]["content"])
        paths = request["requested_paths"]
        assert "mainline_chapters[0].opening_scene" in paths
        assert "mainline_chapters[0].catgirl_situation" in paths
        assert "key_props[0].purpose" in paths
        assert "relationship_arc.stages[0].forbidden_behaviors[0]" in paths
        assert "relationship_arc.stages[0].forbidden_behaviors[2]" not in paths
        assert all("仅压缩表达密度" in item["issue"]["message"] for item in request["requested_replacements"])
        replacements = {}
        for path in paths:
            value = repaired
            for part in path.replace("[", ".").replace("]", "").split("."):
                value = value[int(part)] if part.isdigit() else value[part]
            replacements[path] = value
        return json.dumps({"replacements": replacements}, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(title="组装预算", setup=_generation_setup())["story"]
    assert [call["operation"] for call in calls] == ["numeric_v2_mainline_generation", "numeric_v2_mainline_continuation"]
    assert all(call["max_retries"] == 1 for call in calls)
    assert [call["max_tokens"] for call in calls] == [16000, 5000]
    expected = NumericV2Generator()._generation_result(title="组装预算", normalized_idea=_generation_setup()["brief"],
        normalized_setup=_generation_setup(), candidate=repaired)["story"]
    assert story == expected
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


@pytest.mark.parametrize("structural_error", ["missing_later_stage", "invalid_exit"])
def test_mainline_reports_safe_capacity_with_independent_structure_error(structural_error):
    from utils.tokenize import count_tokens

    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["catgirl_situation"] += " a" * 400
    if structural_error == "missing_later_stage":
        candidate["character_state_arc"]["stages"].pop()
        candidate["mainline_chapters"][-1]["catgirl_situation"] += " a" * 400
        expected_code = "character_state_stage_count_mismatch"
    else:
        candidate["mainline_chapters"][1]["exit_plan"]["accept_input"] = ""
        expected_code = "transition_accept_input_required"
    before = deepcopy(candidate)
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert expected_code in {issue["code"] for issue in issues}
    assert any(issue["code"] == "projected_prompt_field_too_large"
               and issue["path"] == "mainline_chapters[0].catgirl_situation" for issue in issues)
    if structural_error == "missing_later_stage":
        assert not any(issue["code"] == "projected_prompt_field_too_large"
                       and issue["path"] == "mainline_chapters[3].catgirl_situation" for issue in issues)
    assert candidate == before
    assert "projected_prompt_field_too_large" not in {
        issue["code"] for issue in _validate_idea_outline(candidate, minimum=4, maximum=6)
    }


@pytest.mark.parametrize("broken", ["state", "state_list", "state_index", "relationship", "relationship_list",
    "known_facts", "prop_list", "prop_states", "prop_index", "ending"])
def test_mainline_skips_only_capacity_with_missing_or_invalid_contributors(broken):
    from utils.tokenize import count_tokens

    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["catgirl_situation"] += " a" * 400
    candidate["mainline_chapters"][1]["opening_scene"] += " a" * 400
    if broken == "state":
        candidate["character_state_arc"]["stages"][0]["catgirl_state"] = None
    elif broken == "state_list":
        candidate["character_state_arc"]["stages"] = None
    elif broken == "state_index":
        candidate["character_state_arc"]["stages"][0]["chapter_index"] = "first"
    elif broken == "relationship":
        candidate["relationship_arc"]["stages"][0]["stage_ceiling"] = "unknown"
    elif broken == "relationship_list":
        candidate["relationship_arc"]["stages"] = None
    elif broken == "known_facts":
        candidate["relationship_arc"]["stages"][0]["known_player_facts"] = [None]
    elif broken == "prop_states":
        candidate["key_props"][0]["states"] = None
    elif broken == "prop_list":
        candidate["key_props"] = None
    elif broken == "prop_index":
        candidate["key_props"][0]["states"][0]["chapter_index"] = "first"
    else:
        candidate["ending"] = None
    before = deepcopy(candidate)
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    capacity_paths = {issue["path"] for issue in issues if issue["code"] == "projected_prompt_field_too_large"}
    assert any(issue["code"] != "projected_prompt_field_too_large" for issue in issues)
    assert "mainline_chapters[1].opening_scene" in capacity_paths
    assert ("mainline_chapters[0].catgirl_situation" in capacity_paths) is (broken == "ending")
    assert candidate == before


@pytest.mark.parametrize("tokens", [384, 385])
def test_mainline_parallel_capacity_keeps_existing_boundary(tokens):
    from utils.tokenize import count_tokens

    candidate = _idea_outline()
    generator = NumericV2Generator()
    while True:
        story = generator._project_story(title="独立边界", original_idea="", setup={}, outline=candidate, tone=[])
        if count_tokens(story["nodes"][0]["story_beat"]["catgirl_situation"]) >= tokens:
            break
        candidate["mainline_chapters"][0]["catgirl_situation"] += " a"
    assert count_tokens(story["nodes"][0]["story_beat"]["catgirl_situation"]) == tokens
    candidate["mainline_chapters"][1]["exit_plan"]["accept_input"] = ""
    before = deepcopy(candidate)
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert any(issue["code"] == "transition_accept_input_required" for issue in issues)
    assert any(issue["code"] == "projected_prompt_field_too_large" for issue in issues) is (tokens > 384)
    assert candidate == before


@pytest.mark.parametrize("names", ["omitted", None, {},
    {"player_name": "甲", "catgirl_name": "乙"},
    {"player_name": "长名字" * 100, "catgirl_name": "另一名字" * 100}],
    ids=["default", "none", "empty", "named", "long-names"])
def test_independent_capacity_text_matches_full_projection_for_cast_names(names):
    from services.theater_workshop.sdk.generation.numeric_v2 import _projected_prompt_field_issues
    from utils.tokenize import count_tokens

    candidate = _idea_outline()
    before = deepcopy(candidate)
    kwargs = {} if names == "omitted" else {"cast_names": names}
    story = NumericV2Generator()._project_story(title="角色名投影", original_idea="", setup={},
        outline=candidate, tone=[], **kwargs)
    expected = [node["story_beat"][field] for node in story["nodes"]
                for field in (("opening_scene", "catgirl_situation") if node["type"] == "ending"
                              else ("opening_scene", "summary", "narrative_focus", "catgirl_situation"))]
    actual = []

    def counter(text):
        actual.append(text)
        return count_tokens(text)

    issues = _projected_prompt_field_issues(candidate, token_counter=counter,
        cast_names=None if names == "omitted" else names)
    assert actual == expected
    assert bool(issues) is any(count_tokens(text) > 384 for text in expected)
    assert candidate == before


@pytest.mark.parametrize("chapter_index", [True, 1.0], ids=["bool-index", "float-index"])
def test_parallel_capacity_preserves_existing_stage_index_equality(chapter_index):
    from utils.tokenize import count_tokens

    candidate = _idea_outline()
    candidate["character_state_arc"]["stages"][0]["chapter_index"] = chapter_index
    candidate["relationship_arc"]["stages"][0]["chapter_index"] = chapter_index
    candidate["mainline_chapters"][0]["catgirl_situation"] += " a" * 400
    before = deepcopy(candidate)
    # 既有结构校验接受相等索引，真实投影按列表位置拼接；容量门控不能悄悄增加类型限制。
    assert _validate_idea_outline(candidate, minimum=4, maximum=6) == []
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert any(issue["code"] == "projected_prompt_field_too_large"
               and issue["path"] == "mainline_chapters[0].catgirl_situation" for issue in issues)
    assert candidate == before


def test_mainline_repairs_independent_structure_and_capacity_in_same_continuation():
    from utils.tokenize import count_tokens
    from services.theater_workshop.sdk.generation.numeric_v2 import _value_at_path

    repaired = _idea_outline()
    candidate = deepcopy(repaired)
    candidate["mainline_chapters"][0]["catgirl_situation"] += " a" * 400
    candidate["mainline_chapters"][1]["exit_plan"]["accept_input"] = ""
    before = deepcopy(candidate)
    calls = []

    def reply(messages, **options):
        calls.append(options)
        if len(calls) == 1:
            return json.dumps(candidate, ensure_ascii=False)
        request = prompt_payload(messages[1]["content"])
        assert "mainline_chapters[1].exit_plan.accept_input" in request["requested_paths"]
        assert "mainline_chapters[0].catgirl_situation" in request["requested_paths"]
        return json.dumps({"replacements": {path: _value_at_path(repaired, path)
            for path in request["requested_paths"]}}, ensure_ascii=False)

    result = NumericV2Generator(reply, token_counter=count_tokens).generate(
        title="并行校验", setup=_generation_setup())
    expected = NumericV2Generator()._generation_result(title="并行校验",
        normalized_idea=_generation_setup()["brief"], normalized_setup=_generation_setup(), candidate=repaired)
    assert result == expected
    assert candidate == before
    assert [call["operation"] for call in calls] == ["numeric_v2_mainline_generation", "numeric_v2_mainline_continuation"]
    assert [call["max_tokens"] for call in calls] == [16000, 5000]
    assert all(call["max_retries"] == 1 for call in calls)


def test_numeric_v2_generator_resumes_checkpoint_without_regenerating_valid_outline():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0]["owner"] = "player"
    calls = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps({
            "replacements": {
                "mainline_chapters[0].ordered_goals[0].owner": "catgirl",
            },
        }, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(
        title="检查点续写",
        setup=_generation_setup(),
        checkpoint={
            "candidate": candidate,
            "issues": [{"path": "mainline_chapters[0].ordered_goals[0].owner"}],
        },
    )["story"]

    assert len(calls) == 1
    assert calls[0]["operation"] == "numeric_v2_mainline_continuation"
    assert story["nodes"][0]["story_beat"]["goals"][0]["owner"] == "catgirl"


def test_numeric_v2_generator_retries_invalid_json_three_times():
    generator = NumericV2Generator()
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return "not-json"

    generator.call_llm = fake_call

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="无效 JSON", setup=_generation_setup())

    assert calls == 3
    assert caught.value.code == "invalid_model_json"
    assert caught.value.attempts == 3
    assert caught.value.checkpoint is None


def test_numeric_v2_generator_allows_player_marker_as_catgirl_action_target():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0].update({
        "description": "女主把备用钥匙递给男主。",
    })
    candidate["mainline_chapters"][1]["narrative"] = (
        "女主把账单推向男主。账单上的欠费日期让两人意识到中介早有预谋。"
    )
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="角色槽位投影", setup=_generation_setup())["story"]

    assert story["intro"]["player_identity"].startswith("男主，")
    assert story["intro"]["catgirl_identity"].startswith("女主，")
    assert story["nodes"][0]["story_beat"]["goals"][0]["description"] == "女主把备用钥匙递给男主。"
    assert story["nodes"][1]["story_beat"]["summary"].startswith(
        "女主把账单推向男主。"
    )


def test_numeric_v2_generator_projects_long_context_delivery_controls():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["character_state_arc"]["stages"][0]["acting_contract"]["dialogue_policy"] = "optional"
    goal = candidate["mainline_chapters"][0]["ordered_goals"][0]
    goal.update({
        "owner": "player",
        "delivery_type": "semantic_state",
        "evidence_mode": "semantic",
        "anchors": [],
        "sources": ["player_input"],
        "timing": "turn",
        "dialogue_policy_after": "forbidden",
    })
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(
        candidate,
        ensure_ascii=False,
    )

    story = generator.generate(title="长程演绎合同", setup=_generation_setup())["story"]

    delivery = story["nodes"][0]["story_beat"]["goals"][0]["delivery"]
    assert delivery["timing"] == "turn"
    assert "fallback_player_inputs" not in delivery
    assert delivery["state_effects"] == {"dialogue_policy": "forbidden"}


def test_numeric_v2_generator_rejects_player_goal_completed_by_opening():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0].update({
        "owner": "player",
        "delivery_type": "player_action",
        "sources": ["opening"],
        "timing": "opening",
    })
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = fake_call

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="开场不能替玩家行动", setup=_generation_setup())

    assert calls == 3
    assert {issue["code"] for issue in caught.value.issues} == {
        "opening_goal_owner_invalid",
        "player_goal_source_required",
    }


def test_numeric_v2_generator_allows_shared_goal_to_follow_previous_goal():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"].append({
        "owner": "shared",
        "delivery_type": "shared_agreement",
        "description": "双方根据已经核验的旧信同意继续查看下一份记录。",
        "evidence_mode": "semantic",
        "anchors": [],
        "sources": ["previous_goal"],
        "timing": "turn",
        "dialogue_policy_after": "unchanged",
    })
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(
        candidate,
        ensure_ascii=False,
    )

    story = generator.generate(title="共同目标承接上一步", setup=_generation_setup())["story"]

    shared_goal = story["nodes"][0]["story_beat"]["goals"][1]
    assert shared_goal["owner"] == "shared"
    assert shared_goal["delivery"]["source_ids"] == ["goal.mainline_01_goal_01"]


@pytest.mark.parametrize("player_opening", [
    "男主推开库房门。女主随后展示木料。",
    "玩家推开库房门。女主随后展示木料。",
    "他推开库房门。女主随后展示木料。",
])
def test_numeric_v2_generator_does_not_regex_classify_chapter_opening(player_opening):
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][1]["narrative"] = player_opening
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="章节开场模型负责", setup=_generation_setup())["story"]

    assert story["nodes"][1]["story_beat"]["summary"] == player_opening


def test_numeric_v2_generator_does_not_regex_repair_player_action_wording():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][1]["narrative"] = (
        "为了验证日志上的线索，你提议在午夜后巡视站台。女主起初拒绝。"
    )
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(title="玩家开场归属修复", setup=_generation_setup())["story"]

    assert calls == 1
    assert story["nodes"][1]["story_beat"]["summary"] == candidate["mainline_chapters"][1]["narrative"]


def test_numeric_v2_generator_does_not_regex_repair_vague_date_wording():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["narrative"] = (
        "雨水沿着伞架滴落。女主取下一把标有特定日期的旧伞。"
    )
    candidate["mainline_chapters"][0]["ordered_goals"][0].update({
        "description": "女主将旧伞挂回高处。",
    })
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(title="具体证据修复", setup=_generation_setup())["story"]

    assert calls == 1
    assert "特定日期" in story["nodes"][0]["story_beat"]["summary"]


def test_numeric_v2_generated_mainline_compiles_without_route_metric_conditions():
    generator = NumericV2Generator()
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(_idea_outline(), ensure_ascii=False)

    story = generator.generate(title="清河晚风", setup=_generation_setup())["story"]

    compiled = NumericV2Compiler(InProcessPackageGateway()).compile(story)

    assert compiled.story["nodes"][-1]["type"] == "ending"
    assert all(
        route["conditions"] == {"all": []}
        for node in compiled.story["nodes"]
        for route in node["route_gates"]
    )
    first_transition = story["nodes"][0]["route_gates"][0]["transition_contract"]["must_deliver"]
    assert first_transition == [
        "雨声渐缓，花店阁楼的灯在下一次整点时亮起。"
    ]
    assert _idea_outline()["mainline_chapters"][1]["narrative"] not in first_transition[0]
    assert story["nodes"][0]["route_gates"][0]["transition_contract"]["fallback_offer"] == (
        "下一份收信记录已经准备好了。要现在和我一起继续核对吗？"
    )
    assert story["nodes"][0]["route_gates"][0]["transition_contract"]["accept_input"] == (
        "（把下一份记录移到桌前）好，我们继续核对。"
    )
    ending_transition = story["nodes"][-2]["route_gates"][0]["transition_contract"]["must_deliver"]
    assert ending_transition == [
        "最后一封旧信核验完毕，窗外持续多日的雨声终于停下。"
    ]
    assert "fallback_offer" not in story["nodes"][-2]["route_gates"][0]["transition_contract"]
    assert "accept_input" not in story["nodes"][-2]["route_gates"][0]["transition_contract"]


@pytest.mark.parametrize("initial,changes,allowed", [
    ("optional", ["forbidden"], True),
    ("forbidden", ["unchanged"], True),
    ("optional", ["forbidden", "unchanged"], True),
    ("optional", ["forbidden", "required"], False),
    ("optional", ["forbidden", "optional"], False),
    ("optional", ["unchanged"], False),
    ("required", ["unchanged"], False),
])
def test_mainline_empty_fallback_requires_final_typed_forbidden_policy(initial, changes, allowed):
    from utils.tokenize import count_tokens
    candidate = _idea_outline()
    chapter = candidate["mainline_chapters"][0]
    candidate["character_state_arc"]["stages"][0]["acting_contract"]["dialogue_policy"] = initial
    chapter["ordered_goals"] = [
        {**chapter["ordered_goals"][0], "dialogue_policy_after": policy}
        for policy in changes
    ]
    chapter["exit_plan"]["fallback_offer"] = ""
    chapter["exit_plan"]["silent_choice"] = {"destination": "观测舱", "arrangement": "查看封存记录"}

    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)

    assert ("transition_fallback_offer_required" not in {issue["code"] for issue in issues}) is allowed
    if allowed:
        assert not issues


@pytest.mark.parametrize("field,value,code", [
    ("accept_input", "", "transition_accept_input_required"),
    ("fallback_offer", None, "transition_fallback_offer_invalid"),
])
def test_mainline_forbidden_exit_keeps_acceptance_and_present_value_validation(field, value, code):
    candidate = _idea_outline()
    chapter = candidate["mainline_chapters"][0]
    candidate["character_state_arc"]["stages"][0]["acting_contract"]["dialogue_policy"] = "optional"
    chapter["ordered_goals"][0]["dialogue_policy_after"] = "forbidden"
    chapter["exit_plan"]["fallback_offer"] = ""
    chapter["exit_plan"][field] = value

    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)

    assert code in {issue["code"] for issue in issues}


def test_mainline_projects_silent_exit_without_fallback_and_keeps_accept_input():
    from utils.tokenize import count_tokens
    candidate = _idea_outline()
    candidate["character_state_arc"]["stages"][0]["acting_contract"]["dialogue_policy"] = "optional"
    candidate["mainline_chapters"][0]["ordered_goals"][0]["dialogue_policy_after"] = "forbidden"
    candidate["mainline_chapters"][0]["exit_plan"]["fallback_offer"] = ""
    candidate["mainline_chapters"][0]["exit_plan"]["silent_choice"] = {
        "destination": "观测舱", "arrangement": "查看封存记录"}
    generator = NumericV2Generator(token_counter=count_tokens)
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    story = generator.generate(title="禁言出口", setup=_generation_setup())["story"]
    contract = story["nodes"][0]["route_gates"][0]["transition_contract"]

    assert "fallback_offer" not in contract
    assert contract["silent_choice"] == candidate["mainline_chapters"][0]["exit_plan"]["silent_choice"]
    assert contract["accept_input"] == candidate["mainline_chapters"][0]["exit_plan"]["accept_input"]
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


def test_numeric_v2_generator_keeps_original_idea_and_returns_only_derived_setup_fields():
    generator = NumericV2Generator()
    calls: list[dict] = []
    idea = "玩家多年后回到雨季小镇，与守着一封旧信的猫娘重逢，两人必须解开当年的误会并决定未来。"
    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps(_idea_outline(), ensure_ascii=False)

    generator.call_llm = fake_call
    setup = numeric_v2_setup()
    setup["brief"] = idea
    result = generator.generate(title="清河晚风", setup=setup)

    assert len(calls) == 1
    assert calls[0]["max_retries"] == 1
    assert calls[0]["operation"] == "numeric_v2_mainline_generation"
    assert calls[0]["max_tokens"] == 16000
    assert prompt_payload(calls[0]["messages"][1]["content"]) == {
        "core_idea": idea,
            "length": {
                "preset": "short",
                "mainline_chapter_min": 3,
                "mainline_chapter_max": 6,
                "scene_expected_turns_target": 8,
            },
    }
    assert "brief" not in result["setup_updates"]
    assert result["setup_updates"]["relationship"] == "多年未联系、仍保留旧日误会的儿时邻居"
    assert result["setup_updates"]["tone"] == ["克制", "温柔", "雨季怀旧"]
    assert "资深互动小说叙事架构师" in calls[0]["messages"][0]["content"]
    assert "不得参考标题、题材" not in calls[0]["messages"][0]["content"]


def _quality_payload(*, weak_dimension: str | None = None, target_node_id: str = "") -> dict:
    scores = {
        dimension: {
            "score": 82 if dimension != weak_dimension else 68,
            "summary": f"{QUALITY_DIMENSIONS[dimension]['label']}评估说明",
        }
        for dimension in QUALITY_DIMENSIONS
    }
    issues = []
    if weak_dimension:
        issues.append({
            "dimension": weak_dimension,
            # Test doubles must declare specific fields like native scoring, not only automatically revisable tags.
            "repair_targets": [{"node_id": target_node_id, "field": "/summary"}],
            "severity": "major",
            "target_node_ids": [target_node_id],
            "problem": "该部分缺少足够铺垫。",
            "modification_plan": "补足因果铺垫并保持既有结局方向。",
            "expected_result": "转折可以由前文事实自然推出。",
            "preserve": ["保留人物关系的渐进变化"],
            "repair_scope": "text",
        })
    return {
        "scores": scores,
        "strengths": ["双角色关系方向清楚"],
        "metric_advice": {
            "recommended_count": 1,
            "summary": "一个信任指标足以支撑当前路线。",
            "add": [],
            "remove": [],
            "merge": [],
        },
        "relationship_advice": [],
        "issues": issues,
    }


def _quality_wire_payload(payload):
    # Existing report assertions still check persistence; model doubles use the new per-dimension protocol.
    from copy import deepcopy
    wire = deepcopy(payload)
    issues = wire.pop("issues", [])
    for dimension, row in wire.get("scores", {}).items():
        row.setdefault("fact_issue_ids", [])
        row["issues"] = [{key: value for key, value in issue.items() if key != "dimension"}
                         for issue in issues if issue["dimension"] == dimension]
    return wire


def _plan_review_reply(messages):
    # Independent model doubles return each review without silently treating old reports as reviewed.
    plans = prompt_payload(messages[1]["content"])["plans"]
    return json.dumps({"conflicts": [], "checks": [{"issue_id": row["issue_id"], "status": "ready",
        "reason": "测试方案与字段一致", "missing_targets": []} for row in plans]})


def _reviewed_fixture(report, context):
    # For downstream patch tests only: explicitly build plan-reviewed reports; old-report tests never call this helper.
    from services.theater_workshop.sdk.generation.facts import (
        build_contract_targets, build_fact_sources, fact_review_tasks, validate_fact_review,
    )
    from services.theater_workshop.sdk.generation.repair import context_nodes

    _, sources = build_fact_sources(context)
    refs = {row["path"]: ref for ref, row in sources.items()}
    targets = build_contract_targets(context, set(context_nodes(context)))
    request = {"checked_node_ids": list(context_nodes(context)), "contract_targets": [
        {**target, "definition_ref": refs[target["definition_path"]]} for target in targets
    ]}
    from services.theater_workshop.sdk.generation.facts import bind_contract_targets
    bind_contract_targets(request["contract_targets"], sources)
    request["story_outline"] = build_fact_sources(context)[0]
    checks = validate_fact_review(context, _fact_review_payload(request), set(context_nodes(context)),
                                  evidence_sources=sources)["contract_checks"]
    report["contract_check"] = {"status": "clear", "checks": checks, "rehearsal": "not_run"}
    tasks = fact_review_tasks(context)
    node_ids = list(context_nodes(context))
    edges = [{key: task[key] for key in ("source_node_id", "route_id", "target_node_id")}
             for task in tasks if task["kind"] == "transition"]
    report["fact_check"] = {"status": "complete", "checked_node_ids": node_ids,
                            "checked_tasks": [task["id"] for task in tasks], "checked_edges": deepcopy(edges)}
    originals = []
    groups = [("/mainline", context["mainline"]), ("/endings", context["endings"])]
    groups.extend((f"/branches/{index}/nodes", branch["nodes"]) for index, branch in enumerate(context["branches"]))
    for prefix, nodes in groups:
        for index, node in enumerate(nodes):
            originals.extend({"ref": ref, "node_id": node["id"]} for ref, source in sources.items()
                             if source["path"].startswith(f"{prefix}/{index}/"))
    blocks = []
    for edge in edges:
        checked_ids = list(dict.fromkeys((edge["source_node_id"], edge["target_node_id"])))
        payload = _literary_block_payload({"checked_node_ids": checked_ids, "original_sources": originals})
        blocks.append({"block_id": f"fixture:{len(blocks)}", "checked_node_ids": checked_ids,
                       "covered_edges": [deepcopy(edge)], "node_notes": payload["node_notes"]})
    covered_ids = {node_id for block in blocks for node_id in block["checked_node_ids"]}
    for node_id in node_ids:
        if node_id not in covered_ids:
            payload = _literary_block_payload({"checked_node_ids": [node_id], "original_sources": originals})
            blocks.append({"block_id": f"fixture:{len(blocks)}", "checked_node_ids": [node_id],
                           "covered_edges": [], "node_notes": payload["node_notes"]})
    report["literary_coverage"] = {"status": "complete", "checked_node_ids": node_ids,
                                   "checked_edges": deepcopy(edges), "blocks": blocks}
    report["repair_plan_version"] = 3
    for row in [*report.get("issues", []), *report.get("relationship_advice", [])]:
        row["plan_review"] = {"status": "ready", "reason": "测试方案与字段一致", "missing_targets": [], "conflicting_issue_ids": []}
    return report


def _contract_checks(request):
    # Unrelated orchestration tests explicitly supply a clear semantic verdict;
    # dedicated contract tests must still exercise missing and uncertain checks.
    checks = [{
        "target_id": target["id"], "status": "clear",
        "subject": "测试桩：按本项合同核对实际行动主体。",
        "completion_evidence": "测试桩：核对本项合同要求的真实证据与行动权限。",
        "timing": "测试桩：区分既有前情、本幕交付和后续安排的时点。",
        "refusal": "测试桩：玩家拒绝时可留幕，不预定其行动。",
        "alternatives": [],
        "evidence_refs": [target["definition_ref"]],
    } for target in request.get("contract_targets", [])]
    strings = {}
    def collect(value):
        if isinstance(value, dict):
            if set(value) == {"ref", "text"} and isinstance(value["ref"], str): strings[value["ref"]] = value["text"]
            else:
                for child in value.values(): collect(child)
        elif isinstance(value, list):
            for child in value: collect(child)
    collect(request)
    for target, check in zip(request.get("contract_targets", []), checks, strict=True):
        check.update(_matrix_fixture(target, reason_quote=strings.get(target["definition_ref"], "")))
    return checks


def _matrix_fixture(target, *, downstream_ref=None, reason_quote=""):
    """Explicit semantic doubles for unrelated protocol tests; not automatic production clearances."""
    if target.get("kind") == "entry_ownership":
        return {"ownership_checks": [{"unit_id": unit["id"], "quote": unit.get("text", reason_quote[unit.get("start", 0):unit.get("end", 0)]), "subject": "",
            "owner": "environment", "kind": "passive", "authorization_refs": [], "status": "clear"}
            for unit in target["ownership_units"]]}
    if target.get("kind") == "transition_contract":
        return {"choice_checks": [{"choice_quote": reason_quote, "guarantee_ids": [],
            "downstream_refs": [downstream_ref] if downstream_ref else target["downstream_refs"][:],
            "compatible": True, "counterexample": ""}]}
    return {}


def _fact_review_payload(request, issues=()):
    return {"checked_node_ids": request["checked_node_ids"], "issues": deepcopy(list(issues)),
            "contract_checks": _contract_checks(request)}


def _literary_block_payload(request):
    return {"checked_node_ids": request["checked_node_ids"], "node_notes": [{
        "node_id": node_id, "assessment": "测试桩：保留本幕原文，供全局统一评分。",
        "evidence_refs": [next(row["ref"] for row in request["original_sources"]
                               if row["node_id"] == node_id)],
    } for node_id in request["checked_node_ids"]], "issues": []}


def _quality_reply(payload):
    # Literature tests use valid empty fact reports, distinguishing first-stage structural failures from literary-validation failures.
    def reply(messages, **kwargs):
        if kwargs.get("operation") == "numeric_v2_fact_review":
            context = prompt_payload(messages[1]["content"])
            return json.dumps(_fact_review_payload(context))
        if kwargs.get("operation") in {"numeric_v2_literary_block", "numeric_v2_literary_block_format_repair"}:
            return json.dumps(_literary_block_payload(prompt_payload(messages[1]["content"])), ensure_ascii=False)
        if kwargs.get("operation") == "numeric_v2_repair_plan_review":
            return _plan_review_reply(messages)
        return json.dumps(_quality_wire_payload(payload), ensure_ascii=False)
    return reply


def _quality_story_context():
    story = NumericV2Generator()._project_story(
        title="清河晚风",
        original_idea=_generation_setup()["brief"],
        setup=_generation_setup(),
        outline=_idea_outline(),
        tone=["克制", "温柔"],
    )
    authoring = {
        "mainline_node_ids": [f"mainline_{index:02d}" for index in range(1, 5)],
        "key_props": _idea_outline()["key_props"],
    }
    return story, authoring


def test_numeric_v2_quality_assessor_runs_only_when_called_and_returns_node_plans():
    assessor = NumericV2QualityAssessor()
    calls = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        if kwargs.get("operation") in {"numeric_v2_fact_review", "numeric_v2_repair_plan_review",
                                       "numeric_v2_literary_block", "numeric_v2_literary_block_format_repair"}:
            return _quality_reply({})(messages, **kwargs)
        payload = _quality_payload()
        payload["relationship_advice"] = [{
            "repair_targets": [{"node_id": "mainline_01", "field": "/summary"}],
            "target_node_ids": ["mainline_01"],
            "problem": "开场关系仍有误会。",
            "suggestion": "让双方先核验旧信来源。",
            "expected_result": "关系推进建立在共同证据上。",
            "repair_scope": "text",
        }]
        return json.dumps(_quality_wire_payload(payload), ensure_ascii=False)

    assessor.call_llm = fake_call
    story, authoring = _quality_story_context()
    story["nodes"][1]["route_gates"].append({
        "id": "route_to_branch_outside_scope",
        "target_node_id": "branch_scene",
        "conditions": {
            "all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 30}]
        },
    })
    story["nodes"].append({"id": "branch_scene", "type": "scene", "route_gates": [],
                           "story_beat": {"summary": "两人在门廊核对信封上的旧邮戳。"}})
    authoring["route_semantics"] = {
        "route_to_branch_outside_scope": {"label": "当信任达到试探状态"}
    }
    assessment = assessor.assess(story=story, setup=_generation_setup(), authoring=authoring)

    assert assessment["passed"] is True
    assert assessment["overall_score"] == 82.0
    assert set(assessment["scores"]) == set(QUALITY_DIMENSIONS)
    assert len(assessment["content_sha256"]) == 64
    assert assessment["metric_advice"]["current_count"] == 1
    assert assessment["relationship_advice"][0]["target_node_ids"] == ["mainline_01"]
    assert assessment["relationship_advice"][0]["repairable"] is True
    fact_calls = [call for call in calls if call["operation"] == "numeric_v2_fact_review"]
    fact_requests = [prompt_payload(call["messages"][1]["content"]) for call in fact_calls]
    expected_edges = {(node["id"], route["id"], route["target_node_id"])
                      for node in story["nodes"] for route in node.get("route_gates", [])}
    assert {request["audit_task"]["node_id"] for request in fact_requests
            if request["audit_task"]["kind"] == "node"} == {node["id"] for node in story["nodes"]}
    assert {(task["source_node_id"], task["route_id"], task["target_node_id"])
            for request in fact_requests if (task := request["audit_task"])["kind"] == "transition"} == expected_edges
    assert len(fact_calls) == len(story["nodes"]) + len(expected_edges)
    block_calls = [call for call in calls if call["operation"] == "numeric_v2_literary_block"]
    blocks = [prompt_payload(call["messages"][1]["content"]) for call in block_calls]
    assert {(edge["source_node_id"], edge["route_id"], edge["target_node_id"])
            for block in blocks for edge in block["covered_edges"]} == expected_edges
    assert [call["operation"] for call in calls] == [*["numeric_v2_fact_review"] * len(fact_calls),
        *["numeric_v2_literary_block"] * len(block_calls), "numeric_v2_quality_assessment", "numeric_v2_repair_plan_review"]
    global_call = next(call for call in calls if call["operation"] == "numeric_v2_quality_assessment")
    assert "fact_review" in global_call["messages"][0]["content"]
    model_input = prompt_payload(global_call["messages"][1]["content"])
    assert "story_outline" not in model_input
    assert model_input["story_context"]["background"] == story["intro"]["background"]
    assert model_input["story_context"]["key_props"][0]["id"] == "dated_old_letter"
    assert {node["id"] for node in model_input["story_graph"]["nodes"]} == {node["id"] for node in story["nodes"]}
    assert len(model_input["literary_blocks"]) == len(blocks)
    outline = next(block["story_outline"] for block in blocks
                   if any(node["id"] == "mainline_01" for node in block["story_outline"]["mainline"]))
    assert set(outline) == {
        "author_intent", "background", "characters", "metrics",
        "key_props", "mainline", "branches", "endings", "repair_field_sets", "start_node_id",
    }
    assert outline["background"]["text"] == story["intro"]["background"]
    assert outline["key_props"][0]["id"] == "dated_old_letter"
    assert outline["mainline"][0]["opening_scene"]["text"].startswith("雨水沿着花店玻璃")
    assert outline["mainline"][0]["transition_goal"]["text"].startswith("在核对当前记录后")
    assert outline["mainline"][0]["outgoing_routes"][0]["transition_contract"][
        "bridge_scene_narration"
    ]["text"] == "雨声渐缓，花店阁楼的灯在下一次整点时亮起。"
    ending = next(node for block in blocks for node in block["story_outline"]["endings"] if node["id"] == "ending_normal")
    assert ending["opening_scene"]["text"].startswith("雨停后")
    branch = next(branch for block in blocks for branch in block["story_outline"]["branches"]
                  if branch["id"] == "route_to_branch_outside_scope")
    assert branch["nodes"][0]["id"] == "branch_scene"
    assert branch["entry_condition"]["label"]["text"] == "当信任达到试探状态"
    rule, = branch["entry_condition"]["rules"]
    assert (rule["metric"]["text"], rule["op"]["text"], rule["value"]) == ("trust", ">=", 30)
    assert set(outline["mainline"][0]) == {
        "id", "title", "summary", "opening_scene", "goals", "relationship_state",
        "transition_goal", "outgoing_routes", "character_state",
        "narrative_focus", "must_not_happen", "acting_contract",
        "repair_field_set",
    }
    fact_outline = prompt_payload(calls[0]["messages"][1]["content"])["story_outline"]
    sent_rule, = fact_outline["mainline"][0]["completion_contract"]["all"]
    source_rule, = story["nodes"][0]["completion_contract"]["all"]
    assert {**sent_rule, "key": sent_rule["key"]["text"]} == source_rule
    assert "min_turns" not in json.dumps(model_input, ensure_ascii=False)


def test_numeric_v2_quality_assessor_rejects_incomplete_dimension_schema():
    assessor = NumericV2QualityAssessor()
    payload = _quality_payload()
    payload["scores"].pop("emotional_resonance")
    assessor.call_llm = _quality_reply(payload)
    story, authoring = _quality_story_context()

    with pytest.raises(QualityAssessmentError) as caught:
        assessor.assess(story=story, setup=_generation_setup(), authoring=authoring)

    assert caught.value.code == "invalid_quality_assessment"


@pytest.mark.parametrize("score", [75, 100])
@pytest.mark.parametrize("severity", ["minor", "major", "blocking"])
def test_numeric_v2_quality_assessor_keeps_every_issue_for_passing_dimension(score, severity):
    # The user requests displaying everything; minor suggestions do not invalidate qualifying scores, but serious issues must block acceptance.
    assessor = NumericV2QualityAssessor()
    payload = _quality_payload(weak_dimension="plot", target_node_id="mainline_02")
    payload["scores"]["plot"]["score"] = score
    payload["issues"][0]["severity"] = severity
    assessor.call_llm = _quality_reply(payload)
    story, authoring = _quality_story_context()

    assessment = assessor.assess(story=story, setup=_generation_setup(), authoring=authoring)

    assert assessment["passed"] is (severity == "minor")
    assert assessment["failed_dimensions"] == []
    assert assessment["scores"]["plot"]["score"] == score
    assert len(assessment["issues"]) == 1
    assert assessment["issues"][0]["severity"] == severity
    assert assessment["issues"][0]["repairable"] is True


def test_numeric_v2_quality_assessor_optimizes_one_map_node_with_all_relevant_suggestions():
    assessor = NumericV2QualityAssessor()
    story, authoring = _quality_story_context()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension="plot", target_node_id="mainline_02")
    payload["issues"][0]["repair_targets"].append({"node_id": "mainline_02", "field": "/transition_goal"})
    payload["relationship_advice"] = [{
        "repair_targets": [{"node_id": "mainline_02", "field": "/summary"}],
        "target_node_ids": ["mainline_02"],
        "problem": "双方的信任推进缺少共同动作。",
        "suggestion": "让两人共同核验旧信日期，并分别承担一次判断风险。",
        "expected_result": "关系推进由共同选择支撑。",
        "repair_scope": "text",
    }]
    assessment = assessor._validated_assessment(context, payload)
    _reviewed_fixture(assessment, context)
    calls = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps({
            "node_updates": [{
                "node_id": "mainline_02",
                "story_beat": {
                    "summary": "两人共同核验旧信日期，并各自承担判断错误的风险。",
                    "transition_goal": "让共同选择成为下一幕调查与关系推进的直接因果。",
                },
            }],
        }, ensure_ascii=False)

    assessor.call_llm = fake_call
    optimized = assessor.optimize_node(
        story=story,
        setup=_generation_setup(),
        authoring=authoring,
        assessment=assessment,
        node_id="mainline_02",
    )

    assert calls[0]["operation"] == "numeric_v2_quality_single_node_optimization"
    model_input = prompt_payload(calls[0]["messages"][1]["content"])
    assert model_input["target_node"]["id"] == "mainline_02"
    assert {item["source"] for item in model_input["accepted_suggestions"]} == {
        "quality_issue",
        "relationship_advice",
    }
    assert optimized["nodes"][1]["story_beat"]["summary"].startswith("两人共同核验")
    assert optimized["nodes"][0] == story["nodes"][0]
    assert optimized["nodes"][1]["route_gates"] == story["nodes"][1]["route_gates"]


def test_quality_repair_updates_existing_state_text_without_rewriting_scene_or_permissions():
    from copy import deepcopy
    # Confirmed state-text corrections must directly update state fields without forcing rewrites of correct openings.
    assessor = NumericV2QualityAssessor()
    story, authoring = _quality_story_context()
    original = deepcopy(story)
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    assessment = assessor._validated_assessment(
        context, _quality_payload(weak_dimension="plot", target_node_id="mainline_02"),
    )
    _reviewed_fixture(assessment, context)
    assessment["issues"][0]["repair_targets"] = [{"node_id": "mainline_02", "field": "/character_state/catgirl"}]
    replacement = "女主双手空着，旧信已放在柜台上。"
    assessor.call_llm = lambda *_args, **_kwargs: json.dumps({"node_updates": [{
        "node_id": "mainline_02", "story_beat": {
            "character_state": {"catgirl_state": replacement},
        },
    }]}, ensure_ascii=False)
    repaired = assessor.optimize_node(story=story, setup=_generation_setup(), authoring=authoring,
                                     assessment=assessment, node_id="mainline_02")
    expected = deepcopy(original)
    expected["nodes"][1]["story_beat"]["character_state"]["catgirl_state"] = replacement
    assert repaired == expected
    assert story == original
    NumericV2Compiler(InProcessPackageGateway()).compile(repaired)


@pytest.mark.parametrize("state_patch", [
    {}, {"catgirl_state": ""}, {"player_state": []},
    {"scene_boundaries": []}, {"continuity_from_previous": []},
    {"acting_contract": {"dialogue_policy": "forbidden"}},
    {"unknown_field": "女主站在柜台旁。"},
])
def test_quality_state_text_repair_rejects_empty_or_permission_changes(state_patch):
    from copy import deepcopy
    # Correcting held-item/position descriptions does not authorize knowledge/boundary/state-structure changes; failure must not mutate the caller's draft.
    story, _ = _quality_story_context()
    original = deepcopy(story)
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._apply_node_updates(story, {"node_updates": [{
            "node_id": "mainline_02", "story_beat": {"character_state": state_patch},
        }]}, ["mainline_02"])
    assert story == original


@pytest.mark.parametrize("existing_state", [None, {}, {"player_state": "男主站在柜台旁。"}])
def test_quality_state_text_repair_does_not_invent_missing_legacy_state(existing_state):
    from copy import deepcopy
    # This entry repairs existing text only; a revision suggestion cannot create missing subject-state structures in legacy packages.
    story, _ = _quality_story_context()
    story["nodes"][1]["story_beat"]["character_state"] = existing_state
    original = deepcopy(story)
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._apply_node_updates(story, {"node_updates": [{
            "node_id": "mainline_02", "story_beat": {"character_state": {
                "catgirl_state": "女主双手空着。",
            }},
        }]}, ["mainline_02"])
    assert story == original


def test_quality_context_retains_goal_identity_evidence_and_state_effects():
    from copy import deepcopy
    # Scoring must locate incorrect targets and assess evidence/speech changes; input simplification must preserve those bases.
    story, authoring = _quality_story_context()
    goal = story["nodes"][0]["story_beat"]["goals"][0]
    goal["delivery"]["state_effects"] = {"dialogue_policy": "forbidden"}
    original = deepcopy(story)
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    projected = context["mainline"][0]["goals"][0]
    assert projected["id"] == goal["id"]
    assert projected["source_ids"] == goal["delivery"]["source_ids"]
    assert projected["evidence"] == goal["evidence"]
    assert projected["state_effects"] == {"dialogue_policy": "forbidden"}
    projected["source_ids"].clear()
    projected["state_effects"].clear()
    assert story == original


def test_quality_context_retains_delivery_output_and_route_sources_without_expanding_repair_scope():
    from copy import deepcopy
    # Check action subjects against output fields and trace bridge outcomes to source targets; both are read-only.
    story, authoring = _quality_story_context()
    node = story["nodes"][0]
    goal = node["story_beat"]["goals"][0]
    route = node["route_gates"][0]
    route["transition_contract"]["source_ids"] = [f"goal.{goal['id']}"]
    original = deepcopy(story)
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    compact = context["mainline"][0]
    assert compact["goals"][0]["output_field"] == goal["delivery"]["output_field"]
    sources = compact["outgoing_routes"][0]["transition_contract"]["source_ids"]
    assert sources == route["transition_contract"]["source_ids"]
    sources.clear()
    assert story == original
    # Reading delivery sources does not authorize textual revisions to rewrite evidence; existing allowlists still reject that.
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._apply_node_updates(story, {"node_updates": [{
            "node_id": node["id"], "routes": [{"route_id": route["id"],
                "transition_contract": {"source_ids": ["runtime.player_input"]}}],
        }]}, [node["id"]])
    assert story == original


def test_numeric_v2_quality_assessor_marks_structural_plan_as_manual_only():
    assessor = NumericV2QualityAssessor()
    story, authoring = _quality_story_context()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension="plot", target_node_id="mainline_02")
    payload["issues"][0]["modification_plan"] = "在第二章后插入一个新的过渡节点并重连路线。"
    payload["issues"][0]["repair_scope"] = "structure"

    assessment = assessor._validated_assessment(context, payload)
    _reviewed_fixture(assessment, context)

    assert assessment["issues"][0]["repairable"] is False
    with pytest.raises(QualityAssessmentError) as caught:
        assessor.optimize_node(
            story=story,
            setup=_generation_setup(),
            authoring=authoring,
            assessment=assessment,
            node_id="mainline_02",
        )
    assert caught.value.code == "quality_node_not_repairable"


@pytest.mark.parametrize("preset,count", [
    ("short", 2), ("short", 7), ("standard", 5), ("standard", 11),
    ("long", 9), ("long", 17),
])
def test_numeric_v2_generator_rejects_mainline_outside_length_range(preset, count):
    # Relax only the short-story minimum; both out-of-range ends and other lengths remain invalid, not unlimited act counts.
    generator = NumericV2Generator()
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(
        _idea_outline(chapter_count=count),
        ensure_ascii=False,
    )

    with pytest.raises(NumericV2GenerationError) as caught:
        setup = numeric_v2_setup()
        setup["length_preset"] = preset
        setup["brief"] = "玩家来到陌生小镇后遇到猫娘，两人共同寻找失踪的旧友并逐渐建立信任。"
        generator.generate(title="陌生小镇", setup=setup)

    assert caught.value.code == "invalid_mainline_generation"
    assert "mainline_chapters" in {issue["path"] for issue in caught.value.issues}


@pytest.mark.parametrize("preset,count,minimum,maximum", [
    ("short", 3, 3, 6), ("short", 6, 3, 6),
    ("standard", 6, 6, 10), ("standard", 10, 6, 10),
    ("long", 10, 10, 16), ("long", 16, 10, 16),
])
def test_mainline_length_boundaries_generate_without_padding(preset, count, minimum, maximum):
    """Project valid chapter counts directly into the story instead of invoking continuation to invent chapters for an obsolete minimum."""

    generator = NumericV2Generator()
    calls = []

    def fake_call(messages, **kwargs):
        calls.append(messages)
        return json.dumps(_idea_outline(chapter_count=count), ensure_ascii=False)

    generator.call_llm = fake_call
    setup = _generation_setup()
    setup["length_preset"] = preset
    result = generator.generate(title="自然分幕", setup=setup)
    assert len(calls) == 1
    length = prompt_payload(calls[0][1]["content"])["length"]
    assert (length["mainline_chapter_min"], length["mainline_chapter_max"]) == (minimum, maximum)
    story = result["story"]
    assert sum(node["type"] != "ending" for node in story["nodes"]) == count
    assert sum(node["type"] == "ending" for node in story["nodes"]) == 1
    if preset == "short" and count == 3:
        # The new minimum must pass real N.E.K.O compilation; separate endings do not count as a third mainline chapter.
        NumericV2Compiler(InProcessPackageGateway()).compile(story)


def test_numeric_v2_generator_continues_only_missing_transition_contract_fields():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    transition_goal = candidate["mainline_chapters"][0].pop("transition_goal")
    exit_plan = candidate["mainline_chapters"][0].pop("exit_plan")
    calls = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        if len(calls) == 1:
            return json.dumps(candidate, ensure_ascii=False)
        model_input = prompt_payload(messages[1]["content"])
        assert set(model_input["requested_paths"]) == {
            "mainline_chapters[0].transition_goal",
            "mainline_chapters[0].exit_plan",
        }
        return json.dumps({
            "replacements": {
                "mainline_chapters[0].transition_goal": transition_goal,
                "mainline_chapters[0].exit_plan": exit_plan,
            },
        }, ensure_ascii=False)

    generator.call_llm = fake_call
    story = generator.generate(title="转场续写", setup=_generation_setup())["story"]

    assert len(calls) == 2
    assert story["nodes"][0]["story_beat"]["transition_goal"] == transition_goal


def test_numeric_v2_generator_rejects_unknown_key_prop_reference():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["exit_plan"]["carry_props"] = ["missing_prop"]
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="道具引用", setup=_generation_setup())

    assert caught.value.code == "invalid_mainline_generation"
    assert any(
        issue["code"] == "transition_key_prop_unknown"
        and issue["path"] == "mainline_chapters[0].exit_plan.carry_props[0]"
        for issue in caught.value.issues
    )


def test_numeric_v2_generator_allows_multiple_key_prop_changes_in_one_chapter():
    generator = NumericV2Generator()
    candidate = _idea_outline()
    candidate["key_props"][0]["states"].append({
        "chapter_index": 1,
        "owner": "player",
        "state": "女主展示后交由男主暂时核对",
    })
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)

    result = generator.generate(title="同幕道具变化", setup=_generation_setup())

    assert result["key_props"][0]["states"][-1] == {
        "node_id": "mainline_01",
        "owner": "player",
        "state": "女主展示后交由男主暂时核对",
    }


@pytest.mark.parametrize("title,summary,opening,focus,state", [
    ("山棚门前", "两人在棚外商量是否入内检查。",
     "灯盏已亮，女主与男主仍在棚外等候。",
     "开场已经入棚检查完毕，接下来商量去向。",
     "女主仍站在棚外，等候男主决定是否入内。"),
    ("放学整理", "两人整理器材后再商量是否告别。",
     "灯盏已亮，女主仍在整理器材，男主站在门边。",
     "开场已经整理完毕，接下来商量去向。",
     "女主仍在整理器材，等候男主决定是否协助。"),
], ids=["wuxia", "campus"])
def test_numeric_v2_node_enhancement_sends_node_type_context_and_metrics_once(
    title, summary, opening, focus, state,
):
    generator = NumericV2Generator()
    story = NumericV2Generator()._project_story(
        title="清河晚风",
        original_idea="玩家回乡后与猫娘一起查清旧信背后的误会。",
        setup=_generation_setup(),
        outline=_idea_outline(),
        tone=["克制", "温柔"],
    )
    branch = {
        "id": "scene_branch",
        "type": "scene",
        "chapter": title,
        "story_beat": {
            "summary": summary,
            # Refining existing nodes must see their actual openings/states rather than guessing circumstances from summaries alone.
            # Preserve contradictory original timing in input; this test neither judges nor repairs natural language for the model.
            "opening_scene": opening,
            "narrative_focus": focus,
            "character_state": {"catgirl_state": state},
            "goals": [{
                "id": "scene_branch_opening", "owner": "environment",
                "description": "环境的灯盏已经亮起。",
                "delivery": {"type": "environment_fact", "output_field": "scene_update",
                             "source_ids": ["opening.scene_branch"], "timing": "opening"},
            }, {
                "id": "scene_branch_turn", "owner": "player",
                "description": "玩家决定是否参与眼前的活动。",
                "delivery": {"type": "player_action", "output_field": "player_input",
                             "source_ids": ["runtime.player_input"], "timing": "turn"},
            }],
            "must_happen": [""],
            "must_not_happen": [],
            "catgirl_situation": "",
            "transition_goal": "",
        },
        "route_gates": [],
    }
    story["nodes"].append(branch)
    story["nodes"][0]["route_gates"].append({
        "id": "route_to_branch",
        "target_node_id": "scene_branch",
        "priority": 20,
        "conditions": {
            "all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 70}]
        },
        "transition_contract": {
            "reason": "信任足以允许坦白。",
            "must_deliver": ["进入雨夜谈话"],
            "must_preserve": ["旧信仍是真相线索"],
            "tone": "克制",
        },
    })
    calls: list[dict] = []

    def fake_call(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return json.dumps({
            "opening_scene": "雨点敲在花店玻璃上，旧信摊在两人之间。",
            "narrative_focus": "这次坦白是否能被旧信中的日期接住，仍然悬在两人之间。",
            "ordered_goals": [{
                "owner": "player",
                "delivery_type": "player_action",
                "description": "玩家说出可被旧信日期验证的离开原因。",
                "evidence_mode": "semantic",
                "anchors": [],
                "sources": ["player_input"],
            }],
            "must_not_happen": ["猫娘立刻无条件原谅玩家"],
            "character_state": {
                "catgirl_state": "女主身体状态正常，记得上游已经核验的旧信事实。",
                "player_state": "男主身体状态正常，是否坦白仍由玩家决定。",
                "environment_state": "环境延续雨夜花店和桌上的旧信。",
                "acting_contract": {
                    "cognition_state": "normal",
                    "memory_state": "available",
                    "self_reference_mode": "persona_allowed",
                    "persona_scope": "full",
                    "dialogue_policy": "required",
                    "assertable_self_facts": [],
                    "allowed_behaviors": ["核验玩家主动说明的事实"],
                    "forbidden_behaviors": ["替玩家完成坦白"],
                },
                "continuity_from_previous": ["旧信仍是真相线索"],
                "scene_boundaries": ["不得替男主完成尚未由玩家输入的坦白"],
            },
            "catgirl_situation": "她愿意听完解释，但仍用旧信核对玩家的说法。",
            "transition_goal": "让坦白改变两人的认知，并保留是否继续信任的空间。",
        }, ensure_ascii=False)

    generator.call_llm = fake_call
    result = generator.enhance_node(
        story=story,
        node_id="scene_branch",
        key_props=generator._project_key_props(_idea_outline()["key_props"]),
    )

    assert len(calls) == 1
    assert calls[0]["max_retries"] == 1
    assert calls[0]["operation"] == "numeric_v2_node_enhancement"
    model_input = prompt_payload(calls[0]["messages"][1]["content"])
    assert model_input["node_type"] == "scene"
    assert model_input["existing_story_beat"] == {key: value for key, value in branch["story_beat"].items() if key != "summary"}
    assert [goal["delivery"]["timing"] for goal in
            model_input["existing_story_beat"]["goals"]] == ["opening", "turn"]
    assert model_input["node_type_label"] == "幕节点"
    assert model_input["author_input"] == {
        "title": title,
        "summary": summary,
    }
    assert model_input["upstream_nodes"][0]["id"] == "mainline_01"
    assert model_input["incoming_routes"][0]["conditions"]["all"][0]["value"] == 70
    assert model_input["metrics"]["trust"]["increase_criteria"] == ["玩家兑现承诺"]
    assert model_input["key_props"][0]["states"][0]["node_id"] == "mainline_01"
    assert result["opening_scene"] == "雨点敲在花店玻璃上，旧信摊在两人之间。"
    assert result["narrative_focus"] == "这次坦白是否能被旧信中的日期接住，仍然悬在两人之间。"
    assert result["goals"][0]["delivery"]["output_field"] == "player_input"
    assert result["goals"][0]["evidence"] == {"mode": "semantic", "anchors": []}


def _ending_enhancement_case():
    # Ending input is closed; targets mark only opening delivery, with state retaining its valid existing contract.
    generator = NumericV2Generator()
    story = generator._project_story(
        title="雨后旧信", original_idea="核对旧信后保留分歧。",
        setup=_generation_setup(), outline=_idea_outline(), tone=["克制"],
    )
    candidate = {
        "opening_scene": "旧信平放在桌上，女主平静地看着已经核对的日期。",
        "narrative_focus": "女主接受日期记录，但保留对当年选择的不同看法。",
        "ordered_goals": [{
            "owner": "environment", "delivery_type": "environment_fact",
            "description": "结局开场已展示核对后的旧信与女主保留的意见。",
            "evidence_mode": "semantic", "anchors": [], "sources": ["opening"],
            "timing": "opening", "dialogue_policy_after": "unchanged",
        }],
        "must_not_happen": [],
        "character_state": _idea_outline()["character_state_arc"]["ending_stage"],
        "catgirl_situation": "她知道日期已经核实，没有因此放弃原有意见。",
        "transition_goal": "停留在核对结束后的平静状态。",
    }
    return generator, story, candidate


def test_ending_chapter_cannot_bypass_the_repair_projection():
    generator, story, _candidate = _ending_enhancement_case()
    with pytest.raises(QualityAssessmentError, match='quality_repair_outside_plan'):
        NumericV2QualityAssessor._apply_node_updates(story, {'node_updates': [
            {'node_id': 'ending_normal', 'chapter': '偷偷改动的结局标题'}]}, ['ending_normal'])


@pytest.mark.parametrize('bad_goals', [False, True])
def test_enhancement_rejects_null_anchors_and_excessive_goals(bad_goals):
    generator, story, candidate = _ending_enhancement_case()
    if bad_goals:
        candidate['ordered_goals'] *= 9
        expected = 'too_many_goals'
    else:
        candidate['ordered_goals'][0].update(evidence_mode='exact', anchors=[None])
        expected = 'goal_anchor_invalid'
    generator.call_llm = lambda *args, **kwargs: json.dumps(candidate, ensure_ascii=False)
    with pytest.raises(NumericV2GenerationError) as raised:
        generator.enhance_node(story=story, node_id='ending_normal')
    assert expected in {issue['code'] for issue in raised.value.issues}


@pytest.mark.parametrize("copies", [1, 3])
def test_node_enhancement_does_not_accumulate_existing_state_prefix(copies):
    """When the model reuses assembled instructions, both enhancements retain one state description and independent supplements without mutating input."""
    from copy import deepcopy

    generator, story, candidate = _ending_enhancement_case()
    stage = candidate["character_state"]
    state_text = "".join(stage[key] for key in (
        "catgirl_state", "player_state", "environment_state",
    ))
    extra = candidate["catgirl_situation"]
    story["nodes"][-1]["story_beat"]["catgirl_situation"] = state_text * copies + extra
    observed = []

    def echo_context(messages, **_kwargs):
        request = prompt_payload(messages[1]["content"])
        context = request["existing_story_beat"]["catgirl_situation"]
        observed.append(context)
        return json.dumps({**candidate, "catgirl_situation": context}, ensure_ascii=False)

    generator.call_llm = echo_context
    for _ in range(2):
        before = deepcopy(story)
        result = generator.enhance_node(story=story, node_id="ending_normal")
        assert story == before
        assert result["catgirl_situation"] == state_text + extra
        story["nodes"][-1]["story_beat"].update(result)
    assert observed == [state_text * copies + extra, state_text + extra]


def test_character_context_preserves_nonprefix_and_different_state_text():
    """Remove only an exactly matching assembled prefix; quotations, partial matches and older states are not disposable facts."""
    generator, _story, candidate = _ending_enhancement_case()
    stage = candidate["character_state"]
    state_text = "".join(stage[key] for key in (
        "catgirl_state", "player_state", "environment_state",
    ))
    for context in (
        "她在复述纸上的文字：" + state_text,
        stage["catgirl_state"] + "她仍有一个尚未解释的顾虑。",
        "女主站在门边。男主在屋外。环境尚未变化。",
    ):
        assert generator._character_scene_context(stage, context) == state_text + context


@pytest.mark.parametrize("change", [
    {"timing": "turn"},
    {"owner": "player", "delivery_type": "player_action", "sources": ["player_input"], "timing": "turn"},
    {"owner": "catgirl", "delivery_type": "catgirl_dialogue"},
    {"dialogue_policy_after": "forbidden"},
    {"sources": ["player_input"]},
    {"evidence_mode": "exact", "anchors": ["旧信"]},
    None,
])
def test_ending_enhancement_rejects_unplayable_goals_without_mutating_story(change):
    from copy import deepcopy
    # Reproduce completed nodes refined into pending tasks, speech restrictions, or multiple targets; never silently drop invalid targets.
    generator, story, candidate = _ending_enhancement_case()
    if change is None:
        candidate["ordered_goals"].append(deepcopy(candidate["ordered_goals"][0]))
    else:
        candidate["ordered_goals"][0].update(change)
    original = deepcopy(story)
    calls = []
    generator.call_llm = lambda *args, **kwargs: (calls.append(kwargs) or json.dumps(candidate, ensure_ascii=False))
    with pytest.raises(NumericV2GenerationError) as caught:
        generator.enhance_node(story=story, node_id="ending_normal")
    assert "ending_goal_contract_invalid" in {issue["code"] for issue in caught.value.issues}
    assert len(calls) == 1
    assert story == original


def test_ending_enhancement_preserves_opening_delivery_and_compiles():
    # Valid endings remain refinable and compile through production; banning all ending editing is not a fix.
    generator, story, candidate = _ending_enhancement_case()
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)
    update = generator.enhance_node(story=story, node_id="ending_normal")
    ending = next(node for node in story["nodes"] if node["type"] == "ending")
    ending["story_beat"].update(update)
    delivery = update["goals"][0]["delivery"]
    assert delivery["timing"] == "opening"
    assert delivery["source_ids"] == ["opening.ending_normal"]
    assert "state_effects" not in delivery
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


@pytest.mark.parametrize("policy", ["required", "optional", "forbidden"])
def test_enhancement_cannot_invalidate_existing_fixed_entry_route(tmp_path, policy):
    from services.theater_workshop.host import open_workshop
    from .test_sdk_lifecycle import TestConfig

    _, story, candidate = _ending_enhancement_case()
    source, target = story["nodes"][-2:]
    source["route_gates"][0]["transition_contract"]["fixed_entry_only"] = True
    target["story_beat"]["acting_contract"]["dialogue_policy"] = "optional"
    target["story_beat"]["fixed_narrations"] = [{"id": "report", "text": "原文：记录已经归档。",
        "trigger": {"type": "entry"}, "after": [], "required_before_exit": False}]
    candidate["character_state"]["acting_contract"]["dialogue_policy"] = policy

    def reply(messages, **_options):
        assert "fixed_entry_only=true 时保留原文独立入幕" in messages[0]["content"]
        return json.dumps(candidate, ensure_ascii=False)

    host = open_workshop(TestConfig(tmp_path), model_call=reply)
    sdk = host.sdk
    try:
        project = sdk.import_story(story)
        if policy == "required":
            with pytest.raises(NumericV2GenerationError, match="invalid_node_enhancement") as caught:
                sdk.enhance_node(project["project_id"], target["id"], base_revision=project["revision"])
            assert caught.value.issues[0]["code"] == "transition_fixed_entry_only_invalid"
            assert sdk.get_project(project["project_id"]) == project
        else:
            result = sdk.enhance_node(project["project_id"], target["id"], base_revision=project["revision"])["project"]
            assert result["story"]["nodes"][-1]["story_beat"]["acting_contract"]["dialogue_policy"] == policy
            sdk.compile(result["project_id"], base_revision=result["revision"])
    finally:
        sdk.close()


# 节点完善：分别保留上游处境、原始入幕规划与路线来源，不将互斥规划混成已发生事实。

def test_enhancement_receives_direct_source_relationship_and_motivation_verbatim():
    generator, story, candidate = _ending_enhancement_case()
    source, target = story["nodes"][-2:]
    situation = "  女主只接受合作关系；她留下是为核对日期，不是等待关系升温。\n"
    source["story_beat"]["catgirl_situation"] = situation
    original = deepcopy(story)
    calls = []

    def capture(messages, **options):
        data = prompt_payload(messages[1]["content"])
        calls.append(options)
        upstream = next(row for row in data["upstream_nodes"] if row["id"] == source["id"])
        assert upstream["catgirl_situation"] == situation
        earliest = next(row for row in data["upstream_nodes"] if row["id"] == story["nodes"][0]["id"])
        assert "catgirl_situation" not in earliest and "opening_scene" not in earliest
        assert earliest["route_gates"][0]["target_node_id"] == story["nodes"][1]["id"]
        assert data["existing_story_beat"] == {key: value for key, value in target["story_beat"].items() if key != "summary"}
        # 调用方修改请求副本不能回写作者原稿。
        upstream["catgirl_situation"] = "仅修改请求副本。"
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    result = generator.enhance_node(story=story, node_id=target["id"])
    assert story == original
    assert result["opening_scene"] == candidate["opening_scene"]
    assert len(calls) == 1
    assert calls[0]["operation"] == "numeric_v2_node_enhancement"
    assert calls[0]["max_tokens"] == 4000
    assert calls[0]["max_retries"] == 1


def test_enhancement_transports_typed_gates_and_source_evidence_without_duplicate_routes():
    generator, story, candidate = _ending_enhancement_case()
    source, target = story["nodes"][:2]
    incoming_key = f"scene:{source['id']}:permission"
    outgoing_key = f"scene:{target['id']}:returned"
    definitions = {
        incoming_key: {"value_type": "bool", "visibility": "public", "description": "核准 XQ-144 号许可。"},
        outgoing_key: {"value_type": "bool", "visibility": "public", "description": "归还 YQ-799 号样本。"},
    }
    story["fact_contract"]["facts"].update(definitions)
    incoming, outgoing = source["route_gates"][0], target["route_gates"][0]
    for route, key in ((incoming, incoming_key), (outgoing, outgoing_key)):
        route["conditions"] = {"all": [{"type": "fact_equals", "key": key, "value": True}]}
    target["completion_contract"] = {"all": [{"key": outgoing_key, "equals": True}]}
    original = "旧报告写着蓝盒编号 ZX-761。"
    source["story_beat"]["fixed_narrations"] = [{
        "id": "report", "text": original, "trigger": {"type": "entry"}, "after": [], "required_before_exit": False,
    }]
    reason, boundary = "门铃响三次确认本次搬移。", "不得在样本未归还时宣布登记结束。"
    incoming["transition_contract"]["reason"] = reason
    target["story_beat"]["must_not_happen"] = [boundary]
    target["story_beat"]["summary"] = "第二区核对巡检箱里的样本。"

    def capture(messages, **_options):
        serialized = messages[1]["content"]
        data = prompt_payload(serialized)
        assert data["incoming_routes"] == [{**incoming, "source_node_id": source["id"]}]
        assert data["outgoing_routes"] == [{
            **{key: outgoing[key] for key in ("id", "target_node_id", "priority", "conditions")},
            "transition_contract": {"fallback_offer": outgoing["transition_contract"]["fallback_offer"]},
        }]
        assert data["completion_contract"] == target["completion_contract"]
        assert data["fact_definitions"] == definitions
        assert data["upstream_nodes"][0]["entry_narrations"] == [original]
        assert all(serialized.count(text) == 1 for text in (reason, original, boundary, target["story_beat"]["summary"]))
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    target["story_beat"].update(generator.enhance_node(story=story, node_id=target["id"]))
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


def test_enhancement_keeps_mutually_exclusive_upstream_situations_separate():
    generator, story, candidate = _ending_enhancement_case()
    source, target = story["nodes"][:2]
    source["story_beat"]["catgirl_situation"] = "女主暂不信任男主，继续核对是为保留质疑。"
    source["route_gates"][0]["conditions"] = {
        "all": [{"type": "metric_compare", "metric": "trust", "op": "<", "value": 40}]}
    alternate = deepcopy(source)
    alternate.update(id="alternate_source", chapter="另一条入路", type="scene")
    alternate["story_beat"]["catgirl_situation"] = "女主已经接受共同核对，仍不认同当年的选择。"
    alternate["route_gates"][0].update(id="alternate_entry", conditions={
        "all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 40}]})
    story["nodes"].append(alternate)
    original = deepcopy(story)
    calls = []

    def capture(messages, **_options):
        data = prompt_payload(messages[1]["content"])
        calls.append(data)
        upstream = {row["id"]: row for row in data["upstream_nodes"]}
        incoming = {row["source_node_id"]: row for row in data["incoming_routes"]}
        assert set(upstream) == {source["id"], alternate["id"]}
        for node in (source, alternate):
            assert upstream[node["id"]]["catgirl_situation"] == node["story_beat"]["catgirl_situation"]
            assert incoming[node["id"]]["conditions"] == node["route_gates"][0]["conditions"]
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    generator.enhance_node(story=story, node_id=target["id"])
    assert story == original
    assert len(calls) == 1


def test_missing_upstream_situation_remains_unknown_and_excludes_unrelated_future():
    generator, story, candidate = _ending_enhancement_case()
    source, target = story["nodes"][:2]
    source["story_beat"].pop("catgirl_situation")
    source["story_beat"]["summary"] = "摘要写有角色决定，不能据此补造缺失的处境原文。"
    unrelated = deepcopy(source)
    unrelated.update(id="unrelated_future", route_gates=[])
    unrelated["story_beat"]["catgirl_situation"] = "未来唯一处境：女主已在远处开始另一段合作。"
    story["nodes"].append(unrelated)
    original = deepcopy(story)
    calls = []

    def capture(messages, **_options):
        data = prompt_payload(messages[1]["content"])
        calls.append(data)
        upstream = {row["id"]: row for row in data["upstream_nodes"]}
        assert set(upstream) == {source["id"]}
        assert "catgirl_situation" in upstream[source["id"]]
        assert upstream[source["id"]]["catgirl_situation"] is None
        assert unrelated["story_beat"]["catgirl_situation"] not in messages[1]["content"]
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    generator.enhance_node(story=story, node_id=target["id"])
    assert story == original
    assert len(calls) == 1


def _upstream_entry_case(target_kind):
    generator, story, candidate = _ending_enhancement_case()
    source = story["nodes"][0]
    target = story["nodes"][1]
    if target_kind == "branch":
        target = deepcopy(target)
        target.update(id="branch_entry", type="scene", route_gates=[])
        story["nodes"].append(target)
        source["route_gates"].append({**deepcopy(source["route_gates"][0]),
                                      "id": "entry_branch", "target_node_id": target["id"]})
    source["story_beat"]["opening_scene"] = "女主把封好的铜盒留在柜台左侧，男主没有碰它。"
    source["story_beat"]["character_state"].update(
        catgirl_state="女主双手空着，铜盒已经留在柜台左侧。",
        player_state="男主站在窗边，尚未接触铜盒。",
        environment_state="环境中柜台左侧有一个封好的铜盒。")
    original_route = next(route for route in source["route_gates"] if route["target_node_id"] == target["id"])
    original_route["transition_contract"]["must_preserve"] = ["这条入路保留柜台左侧的铜盒。"]
    alternate = deepcopy(source)
    alternate.update(id="alternate_source", type="scene", chapter="另一条入路")
    alternate["story_beat"]["opening_scene"] = "女主站在门边，已经把铜盒收回自己的布袋。"
    alternate["story_beat"]["character_state"].update(
        catgirl_state="女主站在门边，布袋内装着铜盒。",
        player_state="男主仍在窗边，没有替女主保管铜盒。",
        environment_state="环境中柜台已经空出，铜盒位于女主的布袋内。")
    alternate["route_gates"] = [{**deepcopy(original_route), "id": "entry_alternate",
        "conditions": {"all": [{"type": "metric_compare", "metric": "trust", "op": ">=", "value": 40}]},
        "transition_contract": {**deepcopy(original_route["transition_contract"]),
                                "must_preserve": ["另一条入路保留布袋内的铜盒。"]}}]
    story["nodes"].append(alternate)
    unrelated = deepcopy(alternate)
    unrelated.update(id="unrelated_future", route_gates=[])
    unrelated["story_beat"]["opening_scene"] = "不在本目标上游的未来秘密画面。"
    story["nodes"].append(unrelated)
    return generator, story, candidate, target, [source, alternate]


@pytest.mark.parametrize("target_kind", ["mainline"])
def test_native_enhancement_receives_distinct_original_upstream_entry_plans(target_kind):
    generator, story, candidate, target, sources = _upstream_entry_case(target_kind)
    original = deepcopy(story)
    calls = []

    def capture(messages, **options):
        data = prompt_payload(messages[1]["content"])
        calls.append((data, options))
        upstream = {node["id"]: node for node in data["upstream_nodes"]}
        assert set(upstream) == {source["id"] for source in sources}
        for source in sources:
            # 原文允许不同入路有不同规划；投影不能合并为统一的当前游戏事实，也不能从摘要补造。
            assert upstream[source["id"]]["opening_scene"] == source["story_beat"]["opening_scene"]
            assert upstream[source["id"]]["character_state"] == source["story_beat"]["character_state"]
        incoming = {route["source_node_id"]: route for route in data["incoming_routes"]}
        for source in sources:
            route = next(route for route in source["route_gates"] if route["target_node_id"] == target["id"])
            assert incoming[source["id"]]["conditions"] == route["conditions"]
            assert incoming[source["id"]]["transition_contract"] == route["transition_contract"]
        assert data["existing_story_beat"] == {key: value for key, value in target["story_beat"].items() if key != "summary"}
        assert "不在本目标上游的未来秘密画面" not in messages[1]["content"]
        # 请求副本的嵌套状态可由调用方读取和修改，不回写作者稿。
        upstream[sources[0]["id"]]["character_state"]["continuity_from_previous"].append("只改请求副本。")
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    result = generator.enhance_node(story=story, node_id=target["id"])
    assert story == original
    assert len(calls) == 1
    assert calls[0][1]["operation"] == "numeric_v2_node_enhancement"
    assert calls[0][1]["max_tokens"] == 4000
    assert calls[0][1]["max_retries"] == 1
    assert calls[0][1]["thinking"] == {"type": "disabled"}
    assert result["opening_scene"] == candidate["opening_scene"]


def test_legacy_upstream_missing_entry_fields_remains_unknown_without_invented_state():
    generator, story, candidate, target, sources = _upstream_entry_case("mainline")
    source = sources[0]
    source["story_beat"].pop("opening_scene")
    source["story_beat"].pop("character_state")
    original = deepcopy(story)

    def capture(messages, **_options):
        data = prompt_payload(messages[1]["content"])
        row = next(row for row in data["upstream_nodes"] if row["id"] == source["id"])
        assert row.get("opening_scene") is None
        assert row["character_state"] == {}
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    generator.enhance_node(story=story, node_id=target["id"])
    assert story == original


def _upstream_route_graph(*, scene=False):
    generator, story, candidate = _ending_enhancement_case()
    start, target = story["nodes"][0], story["nodes"][-1]
    template = deepcopy(start["route_gates"][0])

    def edge(route_id, destination, *, priority=10, op=">=", value=40):
        return {**deepcopy(template), "id": route_id, "target_node_id": destination,
            "priority": priority, "conditions": {"all": [
                {"type": "metric_compare", "metric": "trust", "op": op, "value": value}]}}

    branches = []
    for node_id in ("left", "right", "join_left", "join_right"):
        node = deepcopy(start)
        node.update(id=node_id, type="scene", chapter=node_id, route_gates=[])
        branches.append(node)
    left, right, join_left, join_right = branches
    start["route_gates"] = [edge("choose_left", "left", op="<"), edge("choose_right", "right")]
    left["route_gates"] = [edge("left_join", "join_left")]
    right["route_gates"] = [edge("right_join", "join_right")]
    join_left["route_gates"] = [edge("left_entry", target["id"])]
    join_right["route_gates"] = [edge("right_entry", target["id"])]
    nodes = [start, *branches, target]
    if scene:
        ending = deepcopy(target)
        target.update(type="scene", terminal=False)
        target.pop("ending_id", None)
        ending.update(id="later_ending", type="ending", terminal=True, ending_id="normal", route_gates=[])
        nodes.append(ending)
        target["route_gates"] = [edge("later", ending["id"])]
    story["nodes"] = nodes
    return generator, story, candidate, target, branches, edge


def _capture_upstream_enhancement_request(generator, story, candidate, target):
    before = deepcopy(story)
    calls = []

    def capture(messages, **options):
        calls.append((deepcopy(messages), options))
        return json.dumps(candidate, ensure_ascii=False)

    generator.call_llm = capture
    result = generator.enhance_node(story=story, node_id=target["id"])
    assert story == before
    assert len(calls) == 1
    assert calls[0][1] == {
        "max_tokens": 4000, "max_retries": 1,
        "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"},
        "operation": "numeric_v2_node_enhancement",
    }
    assert "route_gates" not in result
    data = prompt_payload(calls[0][0][1]["content"])
    assert data["existing_story_beat"] == {key: value for key, value in target["story_beat"].items() if key != "summary"}
    system = calls[0][0][0]["content"]
    return data, system, result


@pytest.mark.parametrize("scene", [False], ids=['ending'])
def test_swapping_remote_edges_changes_request_without_changing_entry_or_author_text(scene):
    generator, story, candidate, target, branches, _edge = _upstream_route_graph(scene=scene)
    first, system, result = _capture_upstream_enhancement_request(generator, story, candidate, target)
    swapped = deepcopy(story)
    by_id = {node["id"]: node for node in swapped["nodes"]}
    by_id["left"]["route_gates"][0]["target_node_id"] = "join_right"
    by_id["right"]["route_gates"][0]["target_node_id"] = "join_left"
    second, second_system, second_result = _capture_upstream_enhancement_request(generator, swapped, candidate, by_id[target["id"]])
    assert first != second
    assert "upstream_nodes.route_gates" in system
    assert "不是完整出口表或已选路线" in system
    assert first["incoming_routes"] == second["incoming_routes"]
    assert system == second_system
    assert result == second_result
    for data, graph in ((first, story), (second, swapped)):
        upstream = {node["id"]: node for node in data["upstream_nodes"]}
        for source in graph["nodes"]:
            if source["id"] in upstream:
                actual = upstream[source["id"]]["route_gates"]
                expected = [route for route in source["route_gates"] if route["target_node_id"] != target["id"]]
                assert len(actual) == len(expected)
                for projected, original in zip(actual, expected, strict=True):
                    assert all(projected[key] == original[key] for key in ("id", "target_node_id", "priority", "conditions"))
        for node in data["upstream_nodes"]:
            node.pop("route_gates")
    # The old projection cannot distinguish these two author graphs at all.
    assert first == second


def test_relevant_parallel_routes_keep_order_priority_and_nested_contract_without_side_branches():
    generator, story, candidate, target, branches, edge = _upstream_route_graph()
    left = branches[0]
    parallel = edge("left_other_condition", "join_left", priority=3, op="<", value=12)
    parallel["transition_contract"].update(
        source_ids=["runtime.player_input"], accept_input_confirmation_only=True,
        must_preserve=["男主继续保管原来的物品，尚未交接。"],
    )
    unrelated = deepcopy(target)
    unrelated.update(id="unrelated_end", chapter="非本目标的侧支", route_gates=[])
    side = edge("side_exit", unrelated["id"], priority=99)
    side["transition_contract"]["reason"] = "只属于无关侧支的唯一去向说明。"
    left["route_gates"] = [parallel, side, *left["route_gates"]]
    story["nodes"].append(unrelated)
    original = deepcopy(story)
    data, _, _ = _capture_upstream_enhancement_request(generator, story, candidate, target)
    upstream = {node["id"]: node for node in data["upstream_nodes"]}
    routes = upstream["left"]["route_gates"]
    assert [route["id"] for route in routes] == [parallel["id"], left["route_gates"][-1]["id"]]
    assert routes[0]["priority"] == 3
    assert routes[0]["conditions"] == parallel["conditions"]
    assert routes[0]["transition_contract"] == {
        "source_ids": ["runtime.player_input"], "accept_input_confirmation_only": True,
        "must_preserve": ["男主继续保管原来的物品，尚未交接。"],
    }
    assert unrelated["id"] not in upstream
    assert side["transition_contract"]["reason"] not in json.dumps(data, ensure_ascii=False)
    # A consumer can edit the request copy without changing the author graph.
    upstream["left"]["route_gates"][0]["conditions"]["all"][0]["value"] = 99
    upstream["left"]["route_gates"][0]["transition_contract"]["must_preserve"].append("只改副本。")
    assert story == original


def test_return_cycle_keeps_current_target_separate_from_upstream_nodes():
    generator, story, candidate, target, branches, edge = _upstream_route_graph(scene=True)
    target["route_gates"].append(edge("return_to_left", "left"))
    original = deepcopy(story)
    data, _, _ = _capture_upstream_enhancement_request(generator, story, candidate, target)
    upstream = {node["id"]: node for node in data["upstream_nodes"]}
    assert set(upstream) == {story["nodes"][0]["id"], *(node["id"] for node in branches)}
    assert target["id"] not in upstream
    assert upstream["join_left"]["route_gates"] == []
    assert target["route_gates"] == original["nodes"][-2]["route_gates"]
    left, right = data["incoming_routes"]
    assert left == {**branches[2]["route_gates"][0], "source_node_id": branches[2]["id"]}
    assert right == {**{key: value for key, value in branches[3]["route_gates"][0].items() if key != "transition_contract"},
                     "source_node_id": branches[3]["id"], "transition_contract_from": left["id"]}


@pytest.mark.parametrize("boundaries", [[], ["不得让女主改写旧信日期"]])
def test_mainline_preserves_explicit_or_empty_state_boundaries(boundaries):
    # Empty arrays mean no extra restrictions; projections must retain explicit restrictions unchanged rather than simplify them away.
    outline = _idea_outline()
    outline["character_state_arc"]["stages"][0]["scene_boundaries"] = boundaries
    generator = NumericV2Generator()
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(outline, ensure_ascii=False)
    result = generator.generate(title="状态边界范围", setup=_generation_setup())
    beat = result["story"]["nodes"][0]["story_beat"]
    assert beat["character_state"]["scene_boundaries"] == boundaries
    assert all(item in beat["must_not_happen"] for item in boundaries)
    # Exercise real N.E.K.O compilation so generator-accepted empty boundaries are consumable by final Runtime packages.
    compiled = NumericV2Compiler(InProcessPackageGateway()).compile(result["story"])
    assert compiled.story["nodes"][0]["story_beat"]["character_state"]["scene_boundaries"] == boundaries


@pytest.mark.parametrize("boundaries", [None, [""], ["不得越界"] * 5])
def test_state_boundary_relaxation_still_rejects_malformed_arrays(boundaries):
    # Relax the count minimum only, not field shape, nonempty-entry requirements, or the four-entry maximum.
    from services.theater_workshop.sdk.generation.numeric_v2 import _validate_character_state_stage
    state = _idea_outline()["character_state_arc"]["stages"][0]
    state["scene_boundaries"] = boundaries
    issues = []
    _validate_character_state_stage(state, "state", issues=issues,
                                    expected_chapter_index=1, continuity_required=False)
    assert any(item["path"] == "state.scene_boundaries" for item in issues)


def test_quality_context_preserves_author_intent_and_terminal_conflicts_without_mutation():
    # Both summaries and endpoint states intentionally contradict; scoring input must retain contradictions rather than normalize for the author.
    from copy import deepcopy
    story, authoring = _quality_story_context()
    ending = next(node for node in story['nodes'] if node['type'] == 'ending')
    ending['story_beat']['summary'] = '合作已经结束。'
    ending['story_beat']['character_state']['player_state'] = '等待答复下一次邀约。'
    ending['story_beat']['must_not_happen'] = ['女主不得新增后续邀约。']
    story['endings'][0]['summary'] = '女主邀请男主下次再来。'
    authoring['character_state_arc'] = {'stages': [{
        'node_id': ending['id'], 'player_state': '滞后的作者缓存。',
    }]}
    old_story, old_authoring = deepcopy(story), deepcopy(authoring)
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    target = context['endings'][0]
    assert context['author_intent'] == _generation_setup()['brief']
    assert target['scene_summary'] == '合作已经结束。'
    assert target['summary'] == '女主邀请男主下次再来。'
    assert target['character_state']['player'] == '等待答复下一次邀约。'
    assert target['must_not_happen'] == ['女主不得新增后续邀约。']
    assert target['acting_contract'] == ending['story_beat']['acting_contract']
    assert target['entry_from']
    target['acting_contract']['allowed_behaviors'].append('修改评分副本。')
    target['must_not_happen'].clear()
    assert story == old_story and authoring == old_authoring


def test_quality_context_preserves_adjacent_delivery_without_legacy_state_cache():
    # Legacy packages can omit state; the formal projection must not cite the editor's old planning cache.
    story, authoring = _quality_story_context()
    first, second = story['nodes'][:2]
    first['story_beat'].pop('character_state')
    authoring['character_state_arc'] = {'stages': [{
        'node_id': first['id'], 'player_state': '尚未进行选择。',
    }]}
    context = NumericV2QualityAssessor._assessment_context(story, {}, authoring)
    source, target = context['mainline'][:2]
    assert context['author_intent'] == ''
    assert source['character_state']['player'] == ''
    assert source['outgoing_routes'][0]['target_node_id'] == target['id']
    assert target['narrative_focus'] == second['story_beat']['narrative_focus']
    assert [item['timing'] for item in target['goals']] == [
        item['delivery']['timing'] for item in second['story_beat']['goals']
    ]
    assert target['must_not_happen'] == second['story_beat']['must_not_happen']


def test_quality_route_issue_resolves_to_owner_and_repairs_only_that_node():
    # Route IDs differ from target-act IDs; bridge repairs must target the source node owning the exit.
    story, authoring = _quality_story_context()
    first = story['nodes'][0]
    route = first['route_gates'][0]
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension='plot', target_node_id=route['id'])
    payload['issues'][0]['target_node_ids'].append(first['id'])
    payload['issues'][0]['repair_targets'] = [{'node_id': first['id'], 'field': '/outgoing_routes/0/transition_contract/bridge_scene_narration'}]
    assessment = NumericV2QualityAssessor._validated_assessment(context, payload)
    _reviewed_fixture(assessment, context)
    assert assessment['issues'][0]['target_node_ids'] == [first['id']]
    assessor = NumericV2QualityAssessor()
    assessor.call_llm = lambda *_args, **_kwargs: json.dumps({'node_updates': [{
        'node_id': first['id'], 'routes': [{'route_id': route['id'],
        'transition_contract': {'bridge_scene_narration': '灯光映亮了下一处工作台。'}}],
    }]}, ensure_ascii=False)
    repaired = assessor.optimize_node(story=story, setup=_generation_setup(),
        authoring=authoring, assessment=assessment, node_id=first['id'])
    assert repaired['nodes'][1:] == story['nodes'][1:]
    assert repaired['nodes'][0]['story_beat'] == first['story_beat']
    assert repaired['nodes'][0]['route_gates'][0]['target_node_id'] == route['target_node_id']


@pytest.mark.parametrize('invalid_target', ['unknown_route', None, 'ambiguous_route'])
def test_quality_does_not_guess_unknown_or_ambiguous_route_ownership(invalid_target):
    # Unknown IDs, invalid shapes, and cross-node duplicate names must not expand optimization authority.
    story, authoring = _quality_story_context()
    for node in story['nodes'][:2]:
        node['route_gates'][0]['id'] = 'ambiguous_route'
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension='plot', target_node_id=invalid_target)
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._validated_assessment(context, payload)


def test_quality_keeps_high_score_suggestions_alongside_low_score_issues():
    # Issue dimensions may outnumber low-score dimensions; do not reject complete reports as malformed.
    from copy import deepcopy
    story, authoring = _quality_story_context()
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension='plot', target_node_id='mainline_01')
    minor = deepcopy(payload['issues'][0])
    minor.update(dimension='prose_style', severity='minor', target_node_ids=['mainline_02'])
    payload['issues'].append(minor)
    report = NumericV2QualityAssessor._validated_assessment(context, payload)
    assert [item['dimension'] for item in report['issues']] == ['plot', 'prose_style']
    assert report['failed_dimensions'] == ['plot']
    assert report['passed'] is False
    # After broadening display, low-score dimensions without issues remain invalid.
    payload['issues'] = [minor]
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._validated_assessment(context, payload)


def test_quality_validates_high_score_issues_instead_of_silently_dropping_them():
    # High scores cannot hide nonexistent repair targets, preventing bad suggestions from entering node optimization.
    story, authoring = _quality_story_context()
    context = NumericV2QualityAssessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension='plot', target_node_id='unknown_node')
    payload['scores']['plot']['score'] = 95
    with pytest.raises(QualityAssessmentError):
        NumericV2QualityAssessor._validated_assessment(context, payload)


def test_literature_reads_review_first_without_losing_story_or_suggestions():
    # Capture real stage requests: read review conclusions first while preserving author order/text and unknown extension fields.
    # Return two effects sharing one fix to verify reading optimization never deletes model-provided opinions server-side.
    from copy import deepcopy
    story, authoring = _quality_story_context()
    assessor = NumericV2QualityAssessor()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    context['author_extension'] = {'z': '保留原文', 'a': '不按字母重排'}
    from services.theater_workshop.sdk.generation.facts import build_fact_sources
    marked, sources = build_fact_sources(context)
    marked_nodes = {node['id']: node for group in ('mainline', 'endings') for node in marked[group]}
    context_nodes = {node['id']: node for group in ('mainline', 'endings') for node in context[group]}
    facts = {'issues': [{'issue_id': 'fact_01'}], 'excluded_issue_ids': ['rejected'],
             'protected_repair_targets': [{'node_id': 'mainline_01', 'field': '/opening_scene'}]}
    original = deepcopy((context, facts))
    payload = _quality_payload(weak_dimension='prose_style', target_node_id='mainline_01')
    duplicate = deepcopy(payload['issues'][0]);duplicate['dimension'] = 'characterization'
    payload['issues'].append(duplicate)
    payload['scores']['plot'].update(score=65, fact_issue_ids=['fact_01'])
    payload['relationship_advice'] = []
    calls = [];blocks = []

    def reply(messages, **kwargs):
        request = prompt_payload(messages[1]['content']);calls.append(kwargs)
        assert request['fact_review'] == facts
        if kwargs['operation'] == 'numeric_v2_literary_block':
            assert 1 <= len(request['checked_node_ids']) <= 2
            outline = request['story_outline']
            assert list(outline) == [key for key in marked if key != 'fact_contract'] + ['repair_field_sets']
            assert list(outline['author_extension']) == ['z', 'a']
            assert outline['author_extension']['z']['text'] == '保留原文'
            assert outline['author_extension']['a']['text'] == '不按字母重排'
            for source in request['original_sources']:
                assert source['path'] == sources[source['ref']]['path']
            for group in ('mainline', 'endings'):
                for node in outline[group]:
                    original_node = context_nodes[node['id']]
                    for field in ('id', 'summary', 'opening_scene', 'outgoing_routes'):
                        assert node[field] == marked_nodes[node['id']][field]
                    assert 'completion_contract' not in node
                    assert outline['repair_field_sets'][node['repair_field_set']] == original_node['text_repair_fields']
                    assert all('evidence' not in goal for goal in node['goals'])
            block = _literary_block_payload(request)
            blocks.append({'block_id': request['block_id'], 'checked_node_ids': request['checked_node_ids'],
                           'covered_edges': request['covered_edges'], 'node_notes': block['node_notes']})
            return json.dumps(block, ensure_ascii=False)
        assert kwargs['operation'] == 'numeric_v2_quality_assessment'
        assert list(request) == ['fact_review', 'story_graph', 'literary_blocks', 'story_context',
                                 'allowed_target_node_ids', 'original_sources', 'retained_local_issues']
        assert request['allowed_target_node_ids'] == sorted(node['id'] for node in story['nodes'])
        assert request['literary_blocks'] == blocks
        note_refs = {ref for block in blocks for note in block['node_notes'] for ref in note['evidence_refs']}
        from services.theater_workshop.sdk.generation.facts import _resolve_pointer
        restored = [{"ref": row["ref"], "path": row["path"],
                     "quote": row.get("quote") or _resolve_pointer(request,row["text_path"])} for row in request['original_sources']]
        assert restored == [{'ref': ref, **sources[ref]} for ref in sorted(note_refs)]
        assert request['story_context']['background'] == context['background']
        assert request['story_context']['key_props'] == context['key_props']
        for node in request['story_graph']['nodes']:
            assert node['summary'] == context_nodes[node['id']]['summary']
            assert node['opening_scene'] == context_nodes[node['id']]['opening_scene']
        return json.dumps(_quality_wire_payload(payload), ensure_ascii=False)

    assessor.call_llm = reply
    report = assessor._assess_literature(context, facts)
    assert len(calls) == len(blocks) + 1
    assert all(call['max_retries'] == 1 for call in calls)
    assert {node_id for block in blocks for node_id in block['checked_node_ids']} == set(context_nodes)
    assert (context, facts) == original
    assert len(report['issues']) == 2
    assert {issue['dimension'] for issue in report['issues']} == {'prose_style', 'characterization'}
    assert report['scores']['plot']['fact_issue_ids'] == ['fact_01']
    assert report['relationship_advice'] == []


def test_single_node_request_limits_cross_node_quality_and_relationship_targets():
    # A real failure sent eight acts' polish fields into one-act revision; both suggestion types authorize only the current node.
    from copy import deepcopy
    assessor = NumericV2QualityAssessor()
    story, authoring = _quality_story_context()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    payload = _quality_payload(weak_dimension='prose_style', target_node_id='mainline_01')
    targets = [{'node_id': node_id, 'field': '/summary'} for node_id in ('mainline_01', 'mainline_02')]
    payload['issues'][0].update(target_node_ids=['mainline_01', 'mainline_02'], repair_targets=targets)
    payload['relationship_advice'] = [{
        'target_node_ids': ['mainline_01', 'mainline_02'], 'repair_targets': deepcopy(targets),
        'problem': '两幕回应缺少各自的具体关切。', 'suggestion': '分别明确本幕回应所针对的选择。',
        'expected_result': '两幕各有回应对象。', 'repair_scope': 'text',
    }]
    report = assessor._validated_assessment(context, payload)
    _reviewed_fixture(report, context)
    original = deepcopy((report, story, authoring));calls = []

    def reply(messages, **kwargs):
        request = prompt_payload(messages[1]['content']);calls.append(kwargs)
        assert len(request['accepted_suggestions']) == 2
        for suggestion in request['accepted_suggestions']:
            assert suggestion['repair_targets'] == targets[:1]
        return json.dumps({'node_updates': [{'node_id': 'mainline_01', 'story_beat': {'summary': '女主说明为何在意本幕旧信的来历，等男主判断。'}}]})

    assessor.call_llm = reply
    candidate = assessor.optimize_node(story=story, setup=_generation_setup(), authoring=authoring,
                                      assessment=report, node_id='mainline_01')
    assert len(calls) == 1 and calls[0]['max_retries'] == 1
    assert (report, story, authoring) == original
    assert candidate['nodes'][1:] == story['nodes'][1:]


def _linked_quality_payload():
    # The model explicitly links local IDs this round; write each issue once and convert to existing report-card IDs in the backend.
    raw = _quality_payload(weak_dimension='prose_style', target_node_id='mainline_01')
    raw['issues'][0]['issue_id'] = 'L1'
    raw['relationship_advice'] = [{
        'issue_id': 'R1', 'target_node_ids': ['mainline_02'],
        'problem': '回应没有说明女主为何在意这次选择。', 'suggestion': '在原演绎方向中说明她的具体关切。',
        'expected_result': '回应与人物关切相连。', 'repair_scope': 'structure',
        'repair_targets': [{'node_id': 'mainline_02', 'field': '/narrative_focus'}],
    }]
    raw['scores']['characterization'].update(score=68, related_issue_ids=['R1'], summary='R1中回应缺乏关切，使人物显得功能化。')
    raw['scores']['pacing'].update(score=70, related_issue_ids=['L1'], summary='L1的重复表达也拖慢信息推进。')
    return raw


def test_literary_low_scores_explicitly_link_existing_issues_without_copying():
    from copy import deepcopy
    story, authoring = _quality_story_context();assessor = NumericV2QualityAssessor()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    raw = _linked_quality_payload();original = deepcopy(raw);calls = []
    def reply(messages, **kwargs):
        calls.append(kwargs)
        return _quality_reply(raw)(messages, **kwargs)
    assessor.call_llm = reply
    report = assessor._assess_literature(context, {'issues': []})
    assert raw == original
    assert sum(call['operation'] == 'numeric_v2_quality_assessment' for call in calls) == 1
    assert all(call['max_retries'] == 1 for call in calls)
    assert len(report['issues']) == 1 and len(report['relationship_advice']) == 1
    assert report['scores']['characterization']['related_issue_ids'] == ['relationship_advice_01']
    assert report['scores']['pacing']['related_issue_ids'] == ['quality_issue_01']
    assert report['scores']['characterization']['summary'] == raw['scores']['characterization']['summary']
    assert report['relationship_advice'][0]['repairable'] is False
    assert report['issues'][0]['repair_node_ids'] == ['mainline_01']
    assert set(report['failed_dimensions']) == {'characterization', 'pacing', 'prose_style'}
    assert report['passed'] is False


@pytest.mark.parametrize('defect', [
    'unknown_ref', 'duplicate_ref', 'string_refs', 'null_refs', 'object_ref',
    'duplicate_id', 'missing_id', 'invalid_id', 'fact_as_literary', 'missing_link',
])
def test_literary_links_reject_missing_ambiguous_or_non_explicit_basis(defect):
    story, authoring = _quality_story_context();assessor = NumericV2QualityAssessor()
    context = assessor._assessment_context(story, _generation_setup(), authoring)
    raw = _linked_quality_payload()
    if defect == 'unknown_ref': raw['scores']['pacing']['related_issue_ids'] = ['L2']
    elif defect == 'duplicate_ref': raw['scores']['pacing']['related_issue_ids'] = ['L1', 'L1']
    elif defect == 'string_refs': raw['scores']['pacing']['related_issue_ids'] = 'L1'
    elif defect == 'null_refs': raw['scores']['pacing']['related_issue_ids'] = None
    elif defect == 'object_ref': raw['scores']['pacing']['related_issue_ids'] = [{}]
    elif defect == 'duplicate_id': raw['relationship_advice'][0]['issue_id'] = 'L1'
    elif defect == 'missing_id': raw['issues'][0].pop('issue_id')
    elif defect == 'invalid_id': raw['issues'][0]['issue_id'] = ['L1']
    elif defect == 'fact_as_literary': raw['scores']['pacing']['related_issue_ids'] = ['fact_01']
    elif defect == 'missing_link': raw['scores']['characterization'].pop('related_issue_ids')
    assessor.call_llm = _quality_reply(raw)
    with pytest.raises(QualityAssessmentError, match='invalid_quality_assessment'):
        assessor._assess_literature(context, {'issues': [{'issue_id': 'fact_01'}]})


def test_start_node_enhancement_allows_empty_prior_continuity_and_preserves_story():
    from copy import deepcopy
    # Valid start acts have no previous act; refinement must not reject them or invent history to pass validation.
    generator, story, candidate = _ending_enhancement_case()
    candidate["character_state"]["continuity_from_previous"] = []
    original = deepcopy(story)
    calls = []
    def call(messages, **kwargs):
        calls.append(messages)
        return json.dumps(candidate, ensure_ascii=False)
    generator.call_llm = call
    result = generator.enhance_node(story=story, node_id=story["start_node_id"])
    assert len(calls) == 1
    model_input = prompt_payload(calls[0][1]["content"])
    assert model_input["node_type"] == "start"
    assert model_input["node_type_label"] == "幕节点"
    assert model_input["upstream_nodes"] == []
    assert result["character_state"]["continuity_from_previous"] == []
    assert story == original


def test_scene_enhancement_still_requires_prior_continuity():
    # The first-act empty-history exception must not extend to later ordinary acts.
    generator, story, candidate = _ending_enhancement_case()
    candidate["character_state"]["continuity_from_previous"] = []
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)
    with pytest.raises(NumericV2GenerationError) as caught:
        generator.enhance_node(story=story, node_id="mainline_02")
    assert "character_state_items_required" in {x["code"] for x in caught.value.issues}


def _fixed_piece(piece_id="letter", *, text="信上写着：{{player_name}}，别回来。", trigger=None, after=None):
    return {"id": piece_id, "text": text, "trigger": trigger or {"type": "entry"},
            "after": after or [], "required_before_exit": False}


def test_mainline_outline_validation_flags_invalid_fixed_narrations():
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["fixed_narrations"] = [
        {"id": "letter", "text": " 前导空白", "trigger": {"type": "entry"}, "after": []},
        _fixed_piece("letter", after=["missing"]),
    ]
    candidate["mainline_chapters"][1]["fixed_narrations"] = [_fixed_piece(f"p{i}") for i in range(9)]
    candidate["ending"]["fixed_narrations"] = [
        _fixed_piece(trigger={"type": "condition", "condition": "玩家拆开信封"}),
    ]

    issues = {(issue["code"], issue["path"]) for issue in _validate_idea_outline(candidate, minimum=4, maximum=6)}

    assert issues == {
        ("fixed_narration_fields_invalid", "mainline_chapters[0].fixed_narrations[0]"),
        ("fixed_narration_text_invalid", "mainline_chapters[0].fixed_narrations[0]"),
        ("fixed_narration_required_invalid", "mainline_chapters[0].fixed_narrations[0]"),
        ("duplicate_fixed_narration_id", "mainline_chapters[0].fixed_narrations[1]"),
        ("fixed_narration_dependency_invalid", "mainline_chapters[0].fixed_narrations[1]"),
        ("too_many_fixed_narrations", "mainline_chapters[1].fixed_narrations"),
        ("fixed_narration_terminal_condition", "ending.fixed_narrations[0]"),
        ("fixed_narration_shape_invalid", "mainline_chapters[0].fixed_narrations"),
        ("fixed_narration_shape_invalid", "mainline_chapters[1].fixed_narrations"),
        ("fixed_narration_shape_invalid", "ending.fixed_narrations"),
    }


def test_mainline_generation_repairs_invalid_fixed_narrations_before_success():
    candidate = _idea_outline()
    candidate["ending"]["fixed_narrations"] = [
        _fixed_piece(trigger={"type": "condition", "condition": "玩家拆开信封"}),
    ]
    calls = []

    def fake_call(messages, **kwargs):
        calls.append(kwargs["operation"])
        if len(calls) == 1:
            return json.dumps(candidate, ensure_ascii=False)
        model_input = prompt_payload(messages[1]["content"])
        assert model_input["requested_paths"] == ["ending.fixed_narrations"]
        return json.dumps({"replacements": {"ending.fixed_narrations": [_fixed_piece()]}},
                          ensure_ascii=False)

    generator = NumericV2Generator()
    generator.call_llm = fake_call
    story = generator.generate(title="固定旁白", setup=_generation_setup())["story"]

    assert calls == ["numeric_v2_mainline_generation", "numeric_v2_mainline_continuation"]
    assert story["nodes"][-1]["story_beat"]["fixed_narrations"] == [_fixed_piece()]
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


def test_mainline_continuation_exception_keeps_candidate_in_checkpoint():
    from services.theater_workshop.sdk import WorkshopError

    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0]["owner"] = "player"
    calls = 0

    def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps(candidate, ensure_ascii=False)
        raise WorkshopError("workshop_model_input_budget_exceeded")

    generator = NumericV2Generator()
    generator.call_llm = fake_call
    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="续写超预算", setup=_generation_setup())

    assert calls == 2
    assert caught.value.code == "workshop_model_input_budget_exceeded"
    assert caught.value.attempts == 2
    assert caught.value.provider_details == {"exception_type": "WorkshopError"}
    assert caught.value.checkpoint["candidate"] == candidate
    assert "mainline_chapters[0].ordered_goals[0].owner" in {
        issue["path"] for issue in caught.value.checkpoint["issues"]
    }
    assert isinstance(caught.value.__cause__, WorkshopError)


def test_mainline_continuation_unexpected_exception_uses_technical_failure_code():
    candidate = _idea_outline()
    candidate["mainline_chapters"][0]["ordered_goals"][0]["owner"] = "player"
    responses = iter([json.dumps(candidate, ensure_ascii=False)])

    def fake_call(*_args, **_kwargs):
        try:
            return next(responses)
        except StopIteration:
            raise TypeError("workshop_model_response_invalid") from None

    generator = NumericV2Generator()
    generator.call_llm = fake_call
    with pytest.raises(NumericV2GenerationError) as caught:
        generator.generate(title="续写异常", setup=_generation_setup())

    assert caught.value.code == "generation_technical_failed"
    assert caught.value.checkpoint["candidate"] == candidate


@pytest.mark.parametrize("choice", [None, {}, {"destination": "观测舱"},
    {"destination": "", "arrangement": "查看记录"},
    {"destination": "观测舱", "arrangement": "查看\n记录"},
    {"destination": "观测舱", "arrangement": "查看记录", "extra": True}])
def test_generated_silent_mainline_rejects_missing_or_malformed_choice(choice):
    from utils.tokenize import count_tokens
    candidate = _idea_outline()
    chapter = candidate["mainline_chapters"][0]
    chapter["ordered_goals"][0]["dialogue_policy_after"] = "forbidden"
    chapter["exit_plan"]["fallback_offer"] = ""
    if choice is not None:
        chapter["exit_plan"]["silent_choice"] = choice
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert any(issue["code"] == "transition_silent_choice_required" for issue in issues)


def test_silent_mainline_without_counter_returns_validation_issue():
    candidate = _idea_outline()
    chapter = candidate["mainline_chapters"][0]
    chapter["ordered_goals"][0]["dialogue_policy_after"] = "forbidden"
    chapter["exit_plan"]["fallback_offer"] = ""
    chapter["exit_plan"]["silent_choice"] = {"destination": "observatory", "arrangement": "read records"}
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6)
    assert any(issue["code"] == "transition_silent_choice_required" for issue in issues)


@pytest.mark.parametrize("field", ["destination", "arrangement"])
@pytest.mark.parametrize("tokens", [30, 31])
def test_mainline_silent_choice_enforces_compiler_token_limit(field, tokens):
    from utils.tokenize import count_tokens
    candidate = _idea_outline()
    chapter = candidate["mainline_chapters"][0]
    chapter["ordered_goals"][0]["dialogue_policy_after"] = "forbidden"
    chapter["exit_plan"]["fallback_offer"] = ""
    choice = {"destination": "观测舱", "arrangement": "查看记录"}
    choice[field] = " a" * tokens
    assert count_tokens(choice[field]) == tokens
    chapter["exit_plan"]["silent_choice"] = choice
    issues = _validate_idea_outline(candidate, minimum=4, maximum=6, token_counter=count_tokens)
    assert any(issue["code"] == "transition_silent_choice_required" for issue in issues) is (tokens > 30)


def test_mainline_drops_unused_silent_choices_on_spoken_and_ending_routes():
    candidate = _idea_outline()
    for chapter in candidate["mainline_chapters"]:
        chapter["exit_plan"]["silent_choice"] = {"destination": "unused"}
    generator = NumericV2Generator()
    generator.call_llm = lambda *_args, **_kwargs: json.dumps(candidate, ensure_ascii=False)
    story = generator.generate(title="普通出口", setup=_generation_setup())["story"]
    for node in story["nodes"]:
        for route in node.get("route_gates", []):
            assert "silent_choice" not in route["transition_contract"]
    NumericV2Compiler(InProcessPackageGateway()).compile(story)


# ---------------------------------------------------------------------------
# Merged from test_transition_phase_projection.py
# ---------------------------------------------------------------------------

# A destination state stays at its own phase instead of becoming a source invariant.
from copy import deepcopy

import pytest

from services.theater_workshop.sdk.generation.numeric_v2 import NumericV2Generator
from .test_numeric_v2_generation import _generation_setup, _idea_outline


@pytest.mark.parametrize("target_index", [1, 4])
@pytest.mark.parametrize("source_state,target_state", [
    ("设备尚未通电。", "设备已通电，指示灯亮起。"),
    ("展柜仍处于关闭状态。", "展柜已打开，展品在灯下可见。"),
])
def test_target_continuity_is_not_copied_into_source_preservation(target_index, source_state, target_state):
    outline = _idea_outline(4)
    source_index = target_index - 1
    outline["mainline_chapters"][source_index]["exit_plan"]["preserve_facts"] = [source_state]
    stage = (outline["character_state_arc"]["stages"][target_index] if target_index < 4
             else outline["character_state_arc"]["ending_stage"])
    stage["continuity_from_previous"] = [target_state]
    before = deepcopy(outline)
    package = NumericV2Generator()._project_story(title="阶段回归", original_idea="阶段状态不混合。",
        setup=_generation_setup(), outline=outline, tone=["自然"])
    invariant = package["nodes"][source_index]["route_gates"][0]["transition_contract"]["must_preserve"]
    assert source_state in invariant
    assert target_state not in invariant
    assert package["nodes"][target_index]["story_beat"]["character_state"]["continuity_from_previous"] == [target_state]
    assert outline == before


# ---------------------------------------------------------------------------
# Merged from test_goal_projection.py
# ---------------------------------------------------------------------------

# Author entry points retain the same formal goal contract when projection is shared.
from copy import deepcopy

import pytest

from services.theater_workshop.sdk.generation.numeric_v2 import NumericV2Generator
from services.theater_workshop.sdk.numeric_v2_branch import NumericV2BranchError, NumericV2BranchService


@pytest.mark.parametrize("kind,owner,output", [
    ("catgirl_dialogue", "catgirl", "performance_dialogue"),
    ("catgirl_action", "catgirl", "performance_action"),
    ("environment_fact", "environment", "scene_update"),
    ("player_action", "player", "player_input"),
    ("shared_agreement", "shared", "shared"),
    ("semantic_state", "shared", "evaluator"),
])
@pytest.mark.parametrize("policy", ["unchanged", "required", "optional", "forbidden"])
@pytest.mark.parametrize("mode", ["exact", "semantic"])
def test_goal_projection_preserves_ids_sources_evidence_and_legacy_effects(kind, owner, output, policy, mode):
    goals = [
        {"owner": "environment", "delivery_type": "environment_fact",
         "description": " 开场事实 ", "evidence_mode": "semantic", "anchors": [],
         "sources": ["opening"], "timing": "opening", "dialogue_policy_after": "unchanged"},
        {"owner": owner, "delivery_type": kind, "description": " 你确认原文 ",
         "evidence_mode": mode, "anchors": [" 原文,} "] if mode == "exact" else [],
         "sources": ["previous_goal", "player_input", "opening"],
         "timing": "turn", "dialogue_policy_after": policy},
    ]
    if kind == "semantic_state" and mode == "exact":
        with pytest.raises(NumericV2BranchError) as error:
            NumericV2BranchService._validate_ordered_goals(goals, path="ordered_goals")
        assert error.value.details["path"] == "ordered_goals[1].evidence_mode"
        return
    original = deepcopy(goals)
    expected = [
        {"id": "scene_01_goal_01", "owner": "environment", "description": "开场事实",
         "evidence": {"mode": "semantic", "anchors": []},
         "delivery": {"type": "environment_fact", "output_field": "scene_update",
                      "source_ids": ["opening.scene_01"], "timing": "opening"}},
        {"id": "scene_01_goal_02", "owner": owner, "description": "你确认原文",
         "evidence": {"mode": mode, "anchors": ["原文,}"] if mode == "exact" else []},
         "delivery": {"type": kind, "output_field": output,
                      "source_ids": ["goal.scene_01_goal_01", "runtime.player_input", "opening.scene_01"],
                      "timing": "turn"}},
    ]
    if policy != "unchanged":
        expected[1]["delivery"]["state_effects"] = {"dialogue_policy": policy}
    normalized = NumericV2BranchService._validate_ordered_goals(goals, path="ordered_goals")
    assert NumericV2Generator._project_chapter_goals("scene_01", {"ordered_goals": goals}) == expected
    assert NumericV2BranchService._project_goals("scene_01", normalized) == expected
    assert goals == original
