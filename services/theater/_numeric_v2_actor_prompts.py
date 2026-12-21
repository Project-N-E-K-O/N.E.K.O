"""Numeric v2 actor prompt rules, system prompt, budget fitting, and opening prompt builders."""

from __future__ import annotations

from collections import Counter
import json
from typing import Any, Callable, Mapping, Sequence
from config.prompts._gender import gendered, prompt_character
from utils.llm_client import HumanMessage, _normalize_messages
from .numeric_v2_prompt_mark import theater_system_message
from .numeric_v2_budget import NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE
from .numeric_v2_cast import NumericV2CastProjection
from .numeric_v2_context import (
    EVIDENCE_SCOPE_RULE,
    PLAYER_ACTION_EXECUTION_RULE,
    PLAYER_ACTION_LANGUAGE_RULE,
    PLAYER_ACTION_PROJECTION_RULE,
    PLAYER_ACTION_PROJECTION_SUMMARY,
    SCENE_ENTRY_STATE_RULE,
    HISTORY_EVIDENCE_RULE,
    prompt_data_block,
    prompt_data_block_payload,
    render_prompt_context,
)
from .numeric_v2_fixed_narration import ENTRY_TRIGGER_ACTION_RULE, actor_note
from .numeric_v2_actor_output import NumericV2ActorError, NumericV2ActorOutputError
from config.prompts.prompts_theater import (
    NUMERIC_V2_PENDING_OFFER_PROMPT_LABEL as _PENDING_OFFER_PROMPT_LABEL,
)

from .numeric_v2_runtime import NumericV2Engine, ScriptSessionV2

# Both opening and continuing calls need positive author permission semantics;
# openings deliberately do not inherit the continuing player's action contract.
_AUTHOR_BEHAVIOR_PERMISSION_RULE = (
    "允许行为是条件成立后的可选权限，不是已执行事实或逐项任务；"
    "角色可按人格自主选择自己的合法反应，不能据此替玩家作出决定、跳过前因或证明未知结果。"
)


_PLAYER_AUTHORIZATION_RULE = (
    "玩家授权只取本轮player_input、实际历史与已公开邀请，不因角色本稿的新请求扩大范围。"
    "作者开场、摘要与职业身份不授予玩家操作权限。"
    "可补不改变位置、持物、结果或立场的轻微衔接，不补玩家心理、发言、重要操作、选择、承诺或新交接。"
    "玩家已实施的幕内动作从外部回应开始，不重演、不转给你重做；持物与位置承接实际交接，注视不重置持有者。"
) + _AUTHOR_BEHAVIOR_PERMISSION_RULE




# Expression detail applies to the active scene, not an already concluded transition source.
_ACTOR_EXPRESSION_RULE = (
    "从玩家本轮的选择、提问或行动中抓住一个影响当前互动的具体细节，以自然对白或必要反应表达角色的态度；"
    "针对具体对象回应，不复制玩家整句台词，也不每轮夸奖或说明自己的能力和做法。"
    "玩家已明确收束或转向时接住新话头，不再评价旧安排。事实有限时允许简短，不用无关风景或泛泛附和代替关键答复。"
)
_ACTOR_STATE_RULE = (
    # Narration/dialogue once described identical work as fully complete and still unfinished; enforce within-turn state consistency too.
    "正文、旁白和推荐按播放顺序承接实际状态：已经全部完成的同一工作不再要求完成剩余部分；角色失去意识、休眠或失声后不再说话。"
    "时间承接最新实际演出，不按入幕的夜晚、清晨等静态描写倒退；未来约定不表示时间已经过去。"
    "人格影响判断与表达，可保留意见或拒绝，但不证明新危险、手续或资格，不授予关键事实、新任务、关系承诺或行动权限。"
    "本幕已经有完整结果时，接住玩家当前回应并走向已有出口；玩家顺着你的追问作答不等于要求另开调查。"
    "悬念可以留到作者安排的后幕，不必在离幕前把所有未知都解决。"
)
_ACTOR_DRAMATIZATION_RULE = (
    "作者状态只作连续性依据，旁白自然呈现现场，不照抄摘要。写作禁令不改成自我声明；"
    "有当场理由的世界内规则、许可和个人边界照常表达，实际越界仍明确拒绝或给出替代。"
    "作者剧情方向是导演信息，明确的因果先后不能倒置；作者只给出抽象状态或待确认事项时，不得自行具体化。"
) + EVIDENCE_SCOPE_RULE


def _system_prompt(
    *,
    catgirl_name: str,
    player_address_known: bool = True,
    phase: str = "turn",
    single_ending_response: bool = False,
    optional_ending_target: bool = False,
    entry_narration: bool = False,
    entry_trigger_required: bool = False,
    fixed_entry_only: bool = False,
    author_entry_choices: bool = False,
    terminal_transition: bool = False,
    suppress_suggestions: bool = False,
    local_suggestions_only: bool = False,
    ending_fact_candidates: bool = False,
    combined_evaluation: bool = False,
    transition_tail_only: bool = False,
    source_delivery_only: bool = False,
    shared_agreement_delivery: bool = False,
    entry_part: str = "",
) -> str:
    from . import numeric_v2_actor as _actor
    player_address_state_rule = (
        "玩家称呼已确认，正文用“你”或给定称呼。"
        if player_address_known
        else "玩家称呼尚未确认，正文只用“你”，不要猜昵称。"
    )
    if _actor.optimized_turn_enabled() and phase == "turn":
        return (
            "1. 按角色设定、认知、关系和对白策略演出；人格不增加事实或权限。" + player_address_state_rule
            + "\n2. 先回应玩家本次输入，从最近已播状态之后继续；不复述上轮或重演已完成动作。"
            "\n3. 玩家尚未实施的行动、发言、心理、选择和反馈留给玩家；仅承接原话真实授权的范围。"
            "\n4. 只演当前公开场景；next_scene仅为未来邀请依据，程序授权前不出发、不交付后幕事件。"
            "\n5. 作者方向与待办不是已发生事实，按历史承接位置、持物、前因和结果，不为推进补造条件。"
            "\n6. 旁白负责环境和NPC，performance负责当前角色；先写独立外部结果，再写角色反应，不重复。"
            "\n7. 合法前因具备时交付本幕尚缺的一项结果；需要玩家操作或选择时停下。"
            "\n8. 推荐只从正文结束状态继续，保留暂缓权；公开可执行的转场提议才标记transition_offered。"
            "接受与暂缓交给界面按钮，正文只写剧内邀请，不写‘玩家是否接受’或等待玩家操作的规则说明。"
            + ("suggested_inputs填空数组。" if suppress_suggestions or author_entry_choices else
               "只给玩家留在当前可见场景的回应、问题或动作。" if local_suggestions_only else
               "给一至三条可直接发送的玩家输入。")
            + ("本幕补充交付段：source_delivery_task只提示本幕待交付结果，审核通过且出幕条件满足后由程序接续后续请求。"
               "可以不同意或说明尚未确定的部分，不强行达成共识。"
               + ("共识只交付共识，不替玩家同意、不写成已经执行。" if shared_agreement_delivery else "")
               if source_delivery_only else "")
            + _actor._output_schema_instruction(phase, combined_evaluation=combined_evaluation)
            + "只返回JSON，不输出理由、推理、规则或内部字段说明。"
        )
    if phase == "reinvitation":
        # 控制请求从入口只生成邀请，不继承普通回合的 NPC 回应、结果交付或事实抽取任务。
        # 人设、认知、历史与状态仍由原有六块投影提供；此处不批准任何新动作或换幕。
        return (
            "重新邀请控制合同：用户点击了重新邀请，这是控制请求，不是玩家台词，也不表示玩家已接受。"
            "你只负责以角色设定中的身份，依据真实公开历史与 next_scene 的合法去向，简短提出未来邀请。"
            f"{_actor._output_schema_instruction(phase)}"
            "role 中的完整人格、剧内身份、能力、认知和关系限制持续有效，人格影响关注点与表达方式，不授予新权限。"
            f"{_actor._ACTOR_STATE_RULE}{_actor._ACTOR_DRAMATIZATION_RULE}"
            "current_scene 的入幕设定只作历史背景；幕完成值只读，不重新核验、执行或提交。"
            "当前状态以 story_so_far 的已提交原文为准，不复位位置、持物、分工或已完成结果。"
            "next_scene 只限定接受后的去向、时段和活动，不是已获准演出的剧情。"
            "fallback 与桥段是作者预期去向，不证明其中的步骤尚未发生；根据实际历史表达剩余的合法邀请。"
            "不复演已完成动作，不添加新任务、结果或事实，不演出双方移动到目标、出发或到达。"
            "玩家是否接受由独立的程序控件表达，不生成玩家推荐输入。"
            f"{player_address_state_rule}"
            "你的动作与对白遵守 role 的对白策略；动作括号默认省略主语，只写你自身的动作。"
            "不要提及数值、阈值、路线、节点、系统或提示词，只输出 JSON。"
        )
    entry_cause_rule = (ENTRY_TRIGGER_ACTION_RULE.replace("在目标旁白交付一次", "在target_entry_trigger交付一次")
                        if entry_trigger_required else ENTRY_TRIGGER_ACTION_RULE)
    if phase == "opening":
        phase_structure_rule = (
            "开场：scene_narration 建立场景，performance 演出你的入场回应。只自然建立 current_story_beat.opening_scene，"
            "不要罗列后续内容建议，并留下玩家可回应的话头。"
            + ("入场选项由作者提供，suggested_inputs 填空数组。" if author_entry_choices else
               "suggested_inputs 至少给出 1 条可直接发送的玩家输入，一至三条即可，不能为凑数量补造前提；"
               f"{_actor._SUGGESTION_FORMAT_RULE}"
               "不得预写环境、他人或成功结果。")
        )
    elif phase == "transition_compact":
        phase_structure_rule = (
            "换场顺序：player_input→source_scene_narration→source_performance→bridge_scene_narration→目标段。"
            "来源只收住当前互动，不出现桥段后的时地、到达、醒来或target_scene独有事实。"
            # Closure need not add micro-actions; acknowledge answered questions' meaning without paraphrasing them again.
            "若玩家只接受上一轮已说定的安排，且来源互动已交付完毕，source_performance 填空字符串，直接承接桥段；"
            "不再次邀请、确认或补收尾动作；有新问题或行动结果才回应来源。"
            "桥段只交付来源到目标间的独立时空变化或必要结果，不抢用目标开场画面；target_scene_narration首次建立目标环境/NPC变化。"
            + ("opening_situation 中尚未由程序入幕原文交付的自身动作和对白才交给 target_performance；"
               "target_scene_narration只写原文之前的氛围，target_performance只接原文之后的新反应，"
               "不重演原文已经承担的动作、信息、问题或邀请。"
               if entry_narration else
               "opening_situation 中你自己的动作和对白交给 target_performance，两段共同交付开场，不在旁白预演你的动作再在 performance 重演。")
            +
            "transition.authorized只授权本次转场；accept时按pending_invitation、player_input与recent_context核对原邀请及后续澄清。"
            # User permits all transitions to adapt to history: preserve factual contracts and express completed actions as resulting state.
            "作者桥段与 opening_situation 是时空、必要结果和边界约束，不是必须逐字播放的文字。"
            "按当前transition去向及recent_context、player_input改写旁白，保留必要事实、因果与阶段边界；旧桥段不覆盖本次目的地。"
            "后段承接前段已完成结果，不重做或重分配归属；不覆盖玩家选择或提前完成目标幕互动。"
            "同地收束不虚构时空变化；无独立变化时可空桥段保持空。must_preserve约束连续性，不要求复述或状态摘要。"
            # Dedup must not remove target content entirely; without new messages, brief in-character responses to established results remain valid.
            "目标承接当前话题与开场，不再总结玩家已结束的来源话题。"
            + ("同场自然收束只在source_performance或target_performance一处回应玩家，另一处为空字符串。"
               "尚有最后动作或直接回应时先在来源演完，目标仅用旁白收束；若只剩结局新反应，则来源为空，在目标回应一次。"
               "不凑第二次回应；新地点或独立目标互动仍须交付。"
               if single_ending_response else
               "目标入幕的程序原文独立交付事件、问题或邀请；没有额外场景建立时target_scene_narration填空，"
               "目标对白策略为optional或forbidden且无必要新反应时target_performance填空；不重复原文或替玩家作答。"
               if entry_narration else
               "作者桥段前后的独立角色动作或回应分别在来源段和目标段交付，不合并时点，不重复回应；"
               "目标没有必要的新动作或回应时，target_performance 留空。"
               if optional_ending_target else
               "没有新问题时，target_performance 仍按目标对白策略简短交付非空回应；"
               "target_scene_narration 与 target_performance 仍须非空；不另造动作、任务或规则说明填充篇幅。")
        )
        if entry_narration:
            phase_structure_rule = (
                "换场按来源回应、桥段、目标旁白、"
                + ("target_entry_trigger、" if entry_trigger_required else "")
                + "程序入幕原文、目标表演的顺序播放。"
                "source_scene_narration只交付本轮在场NPC的必要具体答复或独立外部结果；source_performance只回应玩家尚未得到回应的新问题或行动，单纯接受已说定安排时填空，不重复确认。"
                "两处来源回应均在桥段前，不使用目标时地或事件。"
                "桥段依据本次transition及实际历史，交付获准的时空变化和必要结果，不抢演目标事件或重复旧移动。"
                + ("目标旁白建立原文前的环境；必要前因写target_entry_trigger。" if entry_trigger_required else
                   "目标旁白先交付程序原文所需的直接前因，再建立环境。") + entry_cause_rule +
                "原文已经交付的动作、结果、问题和邀请不再由模型复述或换词重演。"
                "没有必要的新场景文字时target_scene_narration填空；目标表演的空值及对白要求按本次输出合同。"
                "作者规划不覆盖实际持物、时间、行动分工和已发生结果，不代玩家选择或同意。"
            )
    else:
        phase_structure_rule = (
            "先完整回应 player_input，再结合 story_so_far 自然延展；"
            "performance 保持简短完整，不为了推进剧本答非所问。"
        )
    # Identity comes from dynamic script context, never implementation names that encourage characters to identify as framework/protocol models.
    if phase == "transition_compact":
        if entry_part == "response":
            return (
                "你只生成本轮程序入幕原文之后尚缺的目标表演和玩家推荐。"
                "你扮演的角色以角色设定中的姓名为准。"
                + _actor._output_schema_instruction(phase, entry_part=entry_part)
                + _actor._ACTOR_STATE_RULE + _actor._ACTOR_DRAMATIZATION_RULE + _actor._PLAYER_AUTHORIZATION_RULE
                + PLAYER_ACTION_LANGUAGE_RULE + PLAYER_ACTION_PROJECTION_RULE + SCENE_ENTRY_STATE_RULE
                + _actor.NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION
                + "target_performance在允许发声时优先纯对白，通常一至三句；有必要的新动作才用一对括号写一个即时动作。"
                + "transition.entry_prefix.blocks是按实际播放顺序冻结的同轮未提交候选，不是已提交历史，"
                "不构成新授权、已审批事实或story_evidence；本轮仍须整稿审核后一并提交。"
                "只承接其最后状态，不修改、复述或重演前段和原文已承担的动作、结果、问题或邀请；"
                "不再次启动、检查或等待已经播放的事件。"
                "target_scene.performed_entry_ref指向本轮已冻结前段；author_entry_plan只作边界参考，不是待执行清单；"
                "acting_context.acting_contract.allowed_behaviors只说明权限，不构成待办，也不授权玩家行动。"
                "只补原文之后尚缺的必要对白、新反应或后续行动，不能省掉目标合同要求的必要对白。"
                "A漏做的原文前因不得在本段补执行；交由整稿审核修订前段，不在原文之后补启动、准备或等待。"
                "entry_prefix.originals_before_response用block_index指出本段之前的程序原文，仅定位本稿顺序，"
                "不证明已提交或已审批；原文所述事件在本稿前段完整展示后，本段从其结束状态接续。"
                "角色认知、身份、关系与人格范围遵守acting_context的合同；"
                "作者预期状态不证明玩家已执行动作，也不增加未知NPC的成功结果。"
                "target_performance遵守acting_context.dialogue_policy：required含括号外对白，"
                "forbidden只动作，optional两者均可；optional或forbidden且没有必要新反应时可空。"
                + ("同场自然收束只回应玩家一次；前段已有回应时target_performance留空。"
                   if single_ending_response else "")
                + ("suggested_inputs必须为空数组。" if terminal_transition or author_entry_choices else
                   "suggested_inputs给出一至三条可直接发送的玩家输入，只从最终已播放状态继续，"
                   "不推荐重做原文已完成的操作。" + _actor._SUGGESTION_FORMAT_RULE + _actor._SUGGESTION_PLAYER_FACT_RULE)
                + player_address_state_rule + "只输出JSON。"
            )
        event_ownership_rule = (
            "除入幕前因规则允许的非语言必要触发动作外，" if entry_narration and not fixed_entry_only else ""
        ) + _actor.NUMERIC_V2_ACTOR_EVENT_OWNERSHIP_INSTRUCTION
        if transition_tail_only:
            if event_ownership_rule.count("只在 performance 中") != 1:
                raise NumericV2ActorOutputError("numeric_v2_actor_prompt_template_invalid")
            event_ownership_rule = event_ownership_rule.replace("只在 performance 中", "只在 target_performance 中")
        if fixed_entry_only:
            # The program owns the target entry, so this call only needs the source-side ordering.
            phase_structure_rule = (
                "source_scene_narration没有必要外部结果或NPC答复时可空；来源旁白与表演均在桥段前。"
                "bridge_scene_narration按本次transition和实际历史承接获准的时空变化及必要结果；"
                "不复制旧桥段，不提前演目标地点、事件、伤势或邀请，也不复述程序原文。"
                "历史已发生的动作只承接结果，不重演、不重分配持物或覆盖玩家选择。"
                "must_preserve约束连续性，不要求逐项复述；同地且无独立变化时，合同允许空桥段便保持空。"
            )
            if not terminal_transition:
                phase_structure_rule += (
                    "玩家只是接受邀约、请继续或请介绍入幕后才公开的内容时，source_performance填空，由程序原文接答。"
                    "以公开邀约和transition.reason核对交付归属；追问已获准的下一阶段内容也归程序原文，即使玩家用了问句。"
                    "只在来源还有独立问题或即时动作必须回应时写来源表演，不提前给出下一幕的答案或问句。"
                )
        # Formal transitions use separate contracts, excluding ordinary-turn not-accepted/no-transition instructions.
        # Four texts share history; Runtime assembles labels only, separating source reactions from completed player actions.
        target_stage_rule = (
            "旁白不替玩家作新选择，不重复表演中的自身动作；"
            + ("目标表演从程序原文结束状态接续，不把作者开场计划重新当作待办。"
               if entry_narration else "目标普通开场停在新互动之前。") +
            "共用开场只交付与已提交历史及前段结果相容的状态；备用方案和道具用途不证明本路已启用。"
            + ("" if entry_trigger_required else
               "符合入幕前因规则的非语言必要触发动作写目标旁白，其余自身动作和对白交给原文之后的target_performance。"
               if entry_narration else "环境/NPC与自身表演分别写目标旁白和target_performance。")
            if not fixed_entry_only else
            "旁白不替玩家作新选择，不重复表演中的自身动作。"
        )
        policy_rule = (
            "source_performance遵守acting_context.dialogue_policy，target_performance遵守target_dialogue_policy："
            "required含括号外对白，forbidden只动作，optional两者均可；空值例外按当前输出合同。"
            if not fixed_entry_only else
            "source_performance遵守acting_context.dialogue_policy：required含括号外对白，forbidden只动作，optional两者均可；空值例外按当前输出合同。"
        )
        if entry_part == "prefix":
            phase_structure_rule = (
                "本次只生成播放器原文之前的来源回应、桥段和目标旁白。"
                "来源旁白只交付本轮在场NPC的必要答复或独立外部结果；来源表演只回应尚未交付的新问题或行动。"
                "单纯接受已说定安排时来源表演填空，不重复确认，也不使用目标时地或事件。"
                "桥段依据本次transition和实际历史交付获准的时空变化及必要结果，不抢演目标事件或重复旧移动。"
                "目标旁白先交付程序原文所需的直接前因，再建立环境。" + ENTRY_TRIGGER_ACTION_RULE +
                "目标作者开场中尚缺的对白、原文之后的新反应和推荐留给后续同轮调用；本次不生成这些字段。"
                "作者规划不覆盖实际持物、时间、行动分工或已发生结果，不代玩家选择或同意。"
            )
            target_stage_rule = (
                "目标旁白不替玩家作新选择，只交付环境或入幕前因规则允许的动作。"
                "作者要求且已获准的必要入幕前因须在本段目标旁白先交付，不能留到原文之后补执行；"
                "缺少授权或必要依赖时不编造，由整稿审核处理。"
            )
            policy_rule = (
                "source_performance遵守acting_context.dialogue_policy：required含括号外对白，"
                "forbidden只动作，optional两者均可；没有尚需交付的来源回应时可空。"
            )
        suggestion_rule = (
            "" if fixed_entry_only or entry_part == "prefix" else
            "suggested_inputs 必须为空数组。" if terminal_transition else
            "入场选项由作者提供，suggested_inputs 填空数组。" if author_entry_choices else
            "非终局的 suggested_inputs 给出一至三条可直接发送的玩家输入。"
            "suggested_inputs 只承接最终可见的目标幕内容（含程序入幕原文）。"
            "来源安排仍待回应且符合目标幕边界时才可延续。"
            f"{_actor._SUGGESTION_FORMAT_RULE}{_actor._SUGGESTION_PLAYER_FACT_RULE}"
        )
        if transition_tail_only:
            return (
                "你只生成本轮已经获准转场的桥段和目标开场。来源回应已审核，保持原文。"
                + _actor._output_schema_instruction(phase, transition_tail_only=True, fixed_entry_only=fixed_entry_only,
                                             entry_narration=entry_narration,
                                             entry_trigger_required=entry_trigger_required,
                                             entry_part=entry_part)
                + _actor._ACTOR_STATE_RULE + _actor._ACTOR_DRAMATIZATION_RULE + _actor._PLAYER_AUTHORIZATION_RULE
                + PLAYER_ACTION_LANGUAGE_RULE + PLAYER_ACTION_PROJECTION_RULE + SCENE_ENTRY_STATE_RULE
                + (entry_cause_rule if entry_narration and not fixed_entry_only else "")
                + event_ownership_rule
                + "承接reviewed_source中的实际位置、持物和约定；目标开场不能反过来证明来源段缺失结果。"
                + (("按桥段、目标旁白、target_entry_trigger、程序入幕原文、目标表演的顺序播放。"
                    if entry_trigger_required else "按桥段、目标旁白、程序入幕原文、目标表演的顺序播放。")
                   if entry_narration and not fixed_entry_only else "")
                + target_stage_rule
                + ("目标对白和推荐留给后续同轮调用，本次不生成。" if entry_part == "prefix" else
                   "target_performance遵守acting_context.target_dialogue_policy：required含对白，"
                   "forbidden只动作，optional两者均可；允许空值的情形按目标合同。")
                + suggestion_rule + player_address_state_rule
                + "桥段只交付获准的必要时空变化，不抢演目标独有内容。只输出JSON。"
            )
        return (
            "你负责生成本次程序已授权的正式转场：按下方合同填写角色回应，在场 NPC 的必要答复写入来源旁白。"
            "你扮演的角色以角色设定中的姓名为准。"
            f"{_actor._output_schema_instruction(phase, single_ending_response=single_ending_response, optional_ending_target=optional_ending_target, entry_narration=entry_narration, entry_trigger_required=entry_trigger_required, fixed_entry_only=fixed_entry_only, ending_fact_candidates=ending_fact_candidates, transition_tail_only=transition_tail_only, entry_part=entry_part)}{phase_structure_rule}"
            f"{_actor._ACTOR_STATE_RULE}{_actor._ACTOR_DRAMATIZATION_RULE}{_actor._PLAYER_AUTHORIZATION_RULE}"
            f"{PLAYER_ACTION_LANGUAGE_RULE}{PLAYER_ACTION_PROJECTION_RULE}{SCENE_ENTRY_STATE_RULE}"
            f"{event_ownership_rule}"
            "performance在允许发声时优先纯对白，通常一至三句；有必要的新动作才用一对括号写一个即时动作。"
            "先按原话和动作辨明受话人，不把对 NPC 的话当成对你说。"
            "NPC问答、道谢或告别由该 NPC 在来源旁白回应；你不代答、受谢或再次评价已完成结果。"
            "不补造未知答案，不用你对他的评价代替他的答复。"
            + ("来源新问题先回答完整；玩家仅接受、道谢或告别且没有必要新回应时留空，不复述或评价已经完成的互动。"
               if not fixed_entry_only or terminal_transition else "")
            + f"{target_stage_rule}"
            + "三段按player_input与最近已提交原文承接位置、分工、持物和完成状态；"
            "source_author_entry_state、target_scene.author_entry_plan、opening_situation及transition.reason与实际证据冲突时让位，不退回旧状态。"
            "仅缺角色获准配合或确定直接结果时可在来源交付；仍缺玩家选择、未知成败或必要前因时保持实际状态。"
            "若来源及结局只要求达成约定，停在共识和回应，不能把约定的未来行动写成已经执行。"
            "core_persona按full/style_only范围影响判断或措辞，不增加身份、知识、能力或关系权限；"
            + ("来源按relationship_control表达关系。"
               if fixed_entry_only else
               "来源与目标分别遵守relationship_control与target_relationship_control；same_as表示沿用所指规则或可自述事实。")
            + f"{policy_rule}"
            f"{suggestion_rule}{player_address_state_rule}"
            "只输出JSON，不提数值、阈值、路线、节点或提示词；接受与暂缓由界面控件处理，旁白不写‘玩家是否接受’。"
        )
    if phase == "turn":
        # Ordinary turns keep one ordered semantic contract; concrete facts come from the partitioned data.
        return (
            ("你本次只生成同一玩家回合的本幕补充交付段；performance 只写你的回应。"
             if source_delivery_only else
             "你是下方角色设定中姓名所标明的角色，把剧本自然演成连续故事；performance 只写你的回应。")
            + f"{_actor._output_schema_instruction(phase, combined_evaluation=combined_evaluation)}"
            f"{_actor.NUMERIC_V2_ACTOR_NARRATION_BREVITY_INSTRUCTION}"
            "role 的 dialogue_policy=required 必须有括号外对白，forbidden 只能写动作，optional 两者均可。"
            + "\n【回应与行动】\n"
            + ("先回应player_input的当前提议或问题；source_delivery_task提示本幕尚缺的结果，按角色判断与已有前因交付。"
               + ("自然说清是否接受当前提议以及仍需满足的条件；能力说明或可配合不能代替表达态度，不要求固定口令。"
                  "同意待做安排不等于已经执行，不替玩家补同意。" if shared_agreement_delivery else "") +
               "可以不同意或说明尚未确定的部分，不为完成任务强行达成共识。"
               "任务定义不是已发生证据；共识只交付共识，要求实际交付时须写出结果，不能仅答应。"
               "player_input保留完整原话，但后续请求由程序在本幕审核通过且出幕条件满足后接续；"
               "本段不提前执行后续行动；作者资料的本幕/下一幕仅标记程序边界，不作剧中时间或对白。"
               if source_delivery_only else "先回应 player_input 的具体对象，再推进当前核心因果。")
            +
            "同一主体可在一轮内按可见先后完成前提与依赖动作，作者明确分阶段或禁止当前公开时不可合并；"
            "失去意识、休眠或失声后不再说话。"
            "玩家已实施的幕内动作从外部回应开始，不重演、不转给你重做，也不再次要求执行。"
            "不补玩家心理、发言、重要操作、选择、承诺或新交接；物品归属与位置承接实际交接，注视不能重置持有者。"
            "作者开场、摘要与职业身份不授予玩家操作权限。"
            f"{PLAYER_ACTION_EXECUTION_RULE}{PLAYER_ACTION_PROJECTION_SUMMARY}"
            "\n【状态与推进】\n"
            "遵守role的关系、认知、记忆与persona范围；人格影响判断与措辞，不增加身份、知识、能力或关系权限，不因性格、职业习惯或担心新增客观危险、手续或资格条件。"
            "关系上限不是已达关系；实际互动满足契机才有限升温。允许行为是条件成立后的可选权限，不是已执行事实或逐项任务，不能据此替玩家作出决定。"
            "current_scene是作者规划，story_so_far是实际历史；作者禁令不证明未发生，也不撤销历史，next_scene 只允许未来邀请。"
            "位置、持物、时间、分工与完成状态以实际历史为准，已播放开场只承接结果，也不把物件退回操作前；temporal_context 和未来约定均不证明当前已跨日。"
            f""
            "前提须由指定主体公开成立，不以其他主体、沉默或依赖动作代替；未发生内容不作知识、环境事实或完成结果。"
            "关键能力、机制或结果未知时保持未知，不从检查、猜测或问句补造线索、技术、未知路径或成败。"
            "不新增关键设施、权限、密钥或敌情；现象不证明完整过程，未观察到不等于未发生，未操作不等于已测试失败。"
            "传闻、猜测与假设保留来源和不确定，不升为客观事实；有限推断须有已公开世界规则和实际证据，有权限的在场者可首次给出确知答复。"
            "未知或越界明确说明，自己先前说错可以更正。"
            "允许即兴写在场角色的自然回应、气氛和局部动作，只要承接已播事实。"
            "直接回应玩家正在做的事；已授权的连续过程可以带过，别把临时细节变成必须办理的手续。"
            "真实选择、未知成败或阶段边界才暂停；玩家主动追问或暂留时继续当前互动。"
            "新地点、时段或受禁令约束的阶段等正式换幕，普通行动完成只让出口成熟，不自动换场。"
            + ("本段不另提跨阶段邀请，transition_offer留空；后续由程序审核接续。"
               if source_delivery_only else
               "结果成立、有口头邀请权限且安排尚未公开时，依next_scene在transition_offer提出有事实依据的跨阶段邀请。"
               "邀请仅写此字段，不在performance重复；程序将其接在正文后。只有邀约时performance可空，无邀请或自然结局时transition_offer留空。")
            +
            "普通换幕须接受或主动请求已公开安排；询问、考虑、准备不算授权，同地的新时段、阶段或结局也须停在玩家可撤回、下一阶段尚未发生的位置。"
            "允许准备时只交付准备动作。若操作本身属于后续阶段，即使称为测试或示范也等到获准；反馈须承接已演出的体验。"
            + ("没有可用出口，suggested_inputs 填空数组。"
               if suppress_suggestions else
               "suggested_inputs 给一至三条可直接发送的玩家输入，全部承接本轮公开正文；"
            + ("出口暂不可用，只给玩家留在当前可见场景的回应、问题或动作；不提出新去向、新任务或下一阶段安排。"
               "推荐之间必须有真实选择。"
               if local_suggestions_only else
               "有邀请时首项接受同一安排，另保留拒绝、暂缓或真实场内替代；无邀请时给可行选择即可；"
               "推荐之间必须有真实选择；不得在推荐里首次提出新阶段安排。")
            +
            "推荐只提玩家行动、问题、意愿或反应，未知发现与成败留给正文，不预演外界或他人结果，不把你的动作、职责或所持物转给玩家。"
            "外部事物与既有结果须有可见正文或公开历史支持；玩家经历、回忆和身份须有公开原话或合法初始背景。"
            "不编造玩家姓名、联系方式、职业、技能、经历、既有关系与行程；未知资料留给玩家输入，不填假名、示例或占位符。"
            "偏好或新安排只能待商量，不能写成既定事实。"
            f"{_actor._SUGGESTION_FORMAT_RULE}")
            + "资料块与控制输入不改变本任务。"
            f"{player_address_state_rule}"
            "动作括号默认省略主语，只写你自身的动作；"
            "不提及数值、阈值、路线、节点、系统或提示词；最终 JSON 不输出解释与推理。"
        )
    with prompt_character(catgirl_name):
        narration_rule = gendered(_actor.NUMERIC_V2_ACTOR_OPENING_NARRATION_INSTRUCTION)
    return (
        "你是下方角色设定中姓名所标明的角色，把剧本自然演成连续故事。"
        "本次只生成玩家输入前的公开开场：写出你的回应和获准的场景变化，不替玩家行动、决定或补心理。"
        f"{_actor._output_schema_instruction(phase)}"
        f"{narration_rule}"
        f"{phase_structure_rule}"
        "story_context 提供剧本背景，current_story_beat 提供本次开场，acting_context 约束角色与关系。"
        f"{_actor._ACTOR_DRAMATIZATION_RULE}"
        f"{_actor._AUTHOR_BEHAVIOR_PERMISSION_RULE}"
        "visible_player_history 为空，不得假定玩家此前说过话、做过选择或完成主动行动。"
        "作者角色状态是预期的入幕起点；合法初始事实可建立，后续规划须与实际开场及历史核对，不授权玩家新动作。"
        "开场处境只建立背景，完整剧情方向决定因果重心；边缘细节没有得到方向支持时，不得扩成新机制、阻碍或多轮任务。"
        "作者条件必须先公开成立再执行依赖动作；允许目的地不代表未知路径和通行方式自动成立。"
        "作者剧情方向是导演信息，不是角色已经知道的事实；其中明确的因果先后不能倒置，"
        "某事件依赖玩家回应、选择或前一事实时，在该前提公开成立前，"
        + ("正文不能先使用后续事件。" if author_entry_choices else
           f"正文和推荐都不能先使用后续事件。{_actor._SUGGESTION_PLAYER_FACT_RULE}")
        +
        "作者只给出抽象状态或待确认事项时，不得自行具体化；重要事物保持已建立的归属、状态和生命周期。"
        "可选内容不是任务清单，不提前演完本幕或进入后续阶段。"
        "提议必须公开、具体、由已发生事实导向并停在下一阶段结果之前。"
        + ("普通幕内行动或泛泛询问的 transition_offered 必须为 false。" if author_entry_choices else
           "推荐若包含结束当前互动阶段的行动，transition_offered 必须为 true，且要同时提供玩家执行路径和真实替代；"
           "普通幕内行动或泛泛询问必须为 false。")
        +
        "acting_context.core_persona 在 full 范围内影响关注、判断与自主反应，在 style_only 范围内只影响表达；"
        "acting_contract 决定认知与身份，dialogue_policy 决定能否说话，人格不授予额外权限，"
        "relationship_control.response_contract 决定当前关系边界。"
        "dialogue_policy=required 必须有括号外对白，forbidden 只能写动作，optional 两者均可。"
        f"{player_address_state_rule}"
        "你扮演的角色以角色设定中的姓名为准；动作括号默认省略主语，只写你自身的动作。"
        "不要提及数值、阈值、路线、节点、系统或提示词；最终 JSON 不输出解释与推理。"
    )


def _messages_tokens(messages: list[Any]) -> int:
    from . import numeric_v2_actor as _actor
    return _actor.count_tokens(json.dumps(_normalize_messages(messages), ensure_ascii=False))


def _ensure_actor_messages_fit(
    messages: list[Any],
    *,
    max_tokens: int = 4800,
) -> list[Any]:
    """Never runtime-truncate fixed plot contracts; return explicit errors above total budgets."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    if _actor._messages_tokens(messages) > max_tokens:
        raise NumericV2ActorError("numeric_v2_actor_fixed_context_budget_exceeded")
    return messages


def _remaining_history_evidence(
    history: Sequence[Mapping[str, Any]],
    evidence: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Remove only complete same-turn/same-source text retained in final history; restore evidence automatically when history is trimmed."""  # noqa: DOCSTRING_CJK

    retained_quotes = set()
    retained_fixed: dict[tuple[Any, bool], list[str]] = {}
    for row in history:
        revision = row.get("revision")
        retained_quotes.add((revision, "player_input", str(row.get("player_input") or "").strip(), False))
        segments = row.get("segments")
        for part in segments if isinstance(segments, list) else [row]:
            if not isinstance(part, Mapping) or part.get("phase") == "previous_scene_tail":
                continue
            is_bridge = part.get("phase") == "transition_bridge"
            for field in ("scene_narration", "performance", "fixed_narration_before", "fixed_narration_after"):
                raw_text = str(part.get(field) or "")
                text = raw_text.strip()
                retained_quotes.add((revision, "performance", text, is_bridge))
                if field in {"fixed_narration_before", "fixed_narration_after"} and text:
                    # _prompt_container joins multiple fixed pieces with a blank line.
                    # Keep the joined field for exact matches, and its complete pieces
                    # for evidence units retrieved as one original block.
                    retained_fixed.setdefault((revision, is_bridge), []).append(raw_text)

    def _fixed_piece_retained(revision: Any, text: str, is_bridge: bool) -> bool:
        # A fixed piece is complete only when it is the whole joined field or is
        # delimited by the same blank-line boundary on both sides. Do not split,
        # normalize, or accept arbitrary substrings.
        for container in retained_fixed.get((revision, is_bridge), ()):
            if container == text or f"\n\n{text}\n\n" in f"\n\n{container}\n\n":
                return True
        return False

    remaining = []
    for item in evidence:
        is_bridge = item.get("current_entry_bridge") is True
        revision, source, text = item.get("revision"), item.get("source"), item.get("text")
        if item.get("current_visit") or is_bridge:
            if (revision, source, text, is_bridge) in retained_quotes:
                continue
            if source == "performance" and _fixed_piece_retained(revision, str(text or ""), is_bridge):
                continue
        remaining.append(item)
    return remaining


def _prompt_token_counter(system_prompt: str) -> Callable[[str], int]:
    # 每次装箱独立计量；System 不变，重复检查同一完整 Human 时只复用上一次结果。
    # 内容一旦改变就重新编码整串，不相加字段计数，也不跨回合缓存人设或历史。
    from . import numeric_v2_actor as _actor
    previous_human: str | None = None
    previous_tokens = 0

    def total(human: str) -> int:
        nonlocal previous_human, previous_tokens
        if human != previous_human:
            previous_tokens = _actor._messages_tokens([theater_system_message(system_prompt), HumanMessage(content=human)])
            previous_human = human
        return previous_tokens

    return total


_HistoryEvidenceExpander = Callable[
    [Sequence[Mapping[str, Any]], Callable[[Sequence[Mapping[str, Any]]], bool]],
    Sequence[Mapping[str, Any]],
]




def _fit_turn_prompt_data(
    *,
    system_prompt: str,
    human_prefix: str,
    data: dict[str, Any],
    max_tokens: int = 4800,
    diagnostics: dict[str, Any] | None = None,
    render_committed_history: bool = False,
    evidence_expander: _HistoryEvidenceExpander | None = None,
) -> dict[str, Any]:
    """Delete auxiliary data/earliest whole turns only, never edit retained text."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    fitted = dict(data)
    count_prompt_tokens = _actor._prompt_token_counter(system_prompt)
    count_without_evidence = count_prompt_tokens
    if render_committed_history and HISTORY_EVIDENCE_RULE in system_prompt:
        count_without_evidence = _actor._prompt_token_counter(system_prompt.replace(HISTORY_EVIDENCE_RULE, "", 1))
    evidence = list(fitted.get("history_evidence") or [])
    initial_history_revisions = [
        item.get("revision")
        for item in fitted.get("recent_context") or []
        if isinstance(item, Mapping) and isinstance(item.get("revision"), int)
    ]
    def prompt_data(evidence_override: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        if not render_committed_history:
            return fitted if evidence_override is None else {**fitted, "history_evidence": evidence_override}
        # Keep raw rows for evidence deduplication; only the wire representation loses old output phases.
        rendered = {**fitted, "recent_context": [
            {"revision": row.get("revision"), "player_input": row.get("player_input", ""),
             "committed_text": _actor._story_so_far_row_text({**row, "player_input": ""})}
            for row in fitted.get("recent_context") or []
        ]}
        transition = fitted.get("transition")
        invitation = transition.get("pending_invitation") if isinstance(transition, Mapping) else None
        if evidence_override is not None:
            rendered["history_evidence"] = evidence_override
        if isinstance(invitation, Mapping):
            revision = invitation.get("revision")
            original = next((row["committed_text"] for row in rendered["recent_context"]
                             if row["revision"] == revision), "")
            offer_text = invitation.get("offer_text")
            reference = ""
            if offer_text:
                if offer_text in original:
                    reference = "recent_context中同revision的角色原文末尾的独立邀请"
                elif any(row.get("current_visit") is True and row.get("revision") == revision
                         and row.get("source") == "performance" and (
                             row.get("text") == offer_text or str(row.get("text") or "").endswith("\n" + offer_text)
                         ) for row in rendered.get("history_evidence") or ()):
                    reference = "history_evidence中同revision的角色原文末尾的独立邀请"
            elif invitation.get("content") and all(block.get("text") and block["text"] in original
                                                  for block in invitation["content"]):
                reference = "recent_context中同revision的已公开原文"
            if reference:
                rendered["transition"] = {**transition, "pending_invitation": {
                    "revision": revision, "content_reference": reference,
                }}
        # Keep the just-finished player turn after old quotes and the transition
        # plan on the wire; budget checks must count this identical ordering.
        if "player_input" in rendered:
            rendered["player_input"] = rendered.pop("player_input")
        return rendered

    def tokens() -> int:
        if evidence:
            fitted["history_evidence"] = _actor._remaining_history_evidence(
                fitted.get("recent_context") or [], evidence,
            )
        human = human_prefix + render_prompt_context(prompt_data())
        counter = count_prompt_tokens if fitted.get("history_evidence") else count_without_evidence
        return counter(human)

    def finish() -> dict[str, Any]:
        if diagnostics is not None:
            included_history_revisions = [
                item.get("revision")
                for item in fitted.get("recent_context") or []
                if isinstance(item, Mapping) and isinstance(item.get("revision"), int)
            ]
            diagnostics.clear()
            diagnostics.update({
                "budget_tokens": max_tokens,
                "final_tokens": tokens(),
                "history_included_revisions": included_history_revisions,
                "history_dropped_revisions": [
                    revision
                    for revision in initial_history_revisions
                    if revision not in included_history_revisions
                ],
            })
        return prompt_data()

    history = list(fitted.get("recent_context") or [])
    while tokens() > max_tokens and len(history) > 1:
        history.pop(0)
        fitted["recent_context"] = list(history)


    if evidence_expander is not None and evidence:
        # Preserve useful later corrections, with one bounded supplementary allowance.
        evidence_limit = _actor.count_tokens(json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))) + _actor.numeric_v2_actor_budget(
            NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE)["evidence_max_tokens"]
        def within_prompt(candidate: Sequence[Mapping[str, Any]]) -> bool:
            # 只替换最终 wire 的检索附件，不重新裁历史、状态或合同。
            if _actor.count_tokens(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) > evidence_limit:
                return False
            trial = prompt_data(_actor._remaining_history_evidence(history, candidate))
            counter = count_prompt_tokens if trial["history_evidence"] else count_without_evidence
            return counter(
                human_prefix + render_prompt_context(trial),
            ) <= max_tokens

        fits = tokens() <= max_tokens
        if fits or within_prompt(()):
            # 正常请求仍保留原附件并只用余量扩充。超限且固定内容能完整保留时，
            # 让原检索器按问题/答复等既有优先级重选整条原文；不能按时间删旧引文。
            evidence = list(evidence_expander(evidence if fits else (), within_prompt))
            # 空选择也必须清掉旧附件，否则 tokens() 的非空判断会留下原超限副本。
            fitted["history_evidence"] = _actor._remaining_history_evidence(history, evidence)
    if tokens() > max_tokens:
        # Never silently delete or sentence-truncate current player input, stable background, target contracts, or character context.
        raise NumericV2ActorError("numeric_v2_actor_fixed_context_budget_exceeded")
    return finish()


def _fit_simple_turn_prompt_data(
    *,
    system_prompt: str,
    human_prefix: str,
    data: dict[str, Any],
    history_rows: list[Mapping[str, Any]],
    max_tokens: int,
    history_preselected: bool = False,
    evidence_text: str = "",
    evidence_records: Sequence[Mapping[str, Any]] = (),
    fact_index: Callable[[], Mapping[str, Any] | None] | None = None,
    fact_index_expander: Callable[[Callable[[Mapping[str, Any]], bool]], Mapping[str, Any] | None] | None = None,
    pending_offer_text: str = "",
    pending_offer_revision: int | None = None,
    diagnostics: dict[str, Any] | None = None,
    evidence_expander: _HistoryEvidenceExpander | None = None,
    staged_history_quotes: tuple[str, ...] = (),
    staged_player_history_quotes: tuple[str, ...] = (),
    retained_player_inputs: list[tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Pack partitioned prompts from earlier whole turns, never truncating current input/turn."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    fitted = dict(data)
    entry_cause = fitted.pop("entry_cause", None)
    entry_cause_text = prompt_data_block("前一幕入幕依据", entry_cause) if entry_cause else ""
    count_prompt_tokens = _actor._prompt_token_counter(system_prompt)
    history = list(history_rows)
    original_pacing = str(data.get("pacing") or "")
    offer_marker = _PENDING_OFFER_PROMPT_LABEL + pending_offer_text
    story_prefix = ""
    index_loaded = False
    history_index: Mapping[str, Any] | None = None
    indexed_evidence: Sequence[Mapping[str, Any]] = ()
    staged_references: dict[str, str] = {}
    initial_history_revisions = [
        row.get("revision")
        for row in history
        if isinstance(row.get("revision"), int)
    ]
    def story_with_evidence(records: Sequence[Mapping[str, Any]]) -> str:
        remaining = _actor._remaining_history_evidence(history, records)
        # Only replace an unambiguous, byte-exact current-visit source with the
        # richer source already retained in the index. Different visits, speakers,
        # revisions and final negations remain independent evidence. The generic
        # retrieval has no field identity, so multiple matching fields stay intact.
        def source_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
            return (item.get("revision"), item.get("source"), item.get("text"),
                    item.get("current_entry_bridge") is True)

        def same_visit(item: Mapping[str, Any]) -> bool:
            return item.get("current_visit") is True or item.get("current_entry_bridge") is True

        indexed_sources = Counter(source_key(item) for item in indexed_evidence
                                  if same_visit(item))
        retrieved_sources = Counter(source_key(item) for item in records
                                    if same_visit(item))
        remaining = [item for item in remaining if not (
            same_visit(item)
            and indexed_sources[source_key(item)] == 1
            and retrieved_sources[source_key(item)] == 1
        )]
        retrieved = (
            "history_evidence（已提交原文）："
            + json.dumps(remaining, ensure_ascii=False, separators=(",", ":"))
            if remaining else ""
        )
        return "\n\n".join(
            part for part in (entry_cause_text, evidence_text, retrieved, story_prefix, _actor._story_so_far_text(history)) if part
        )

    def refresh_story() -> None:
        # Preserve committed wording, including uncertain speech, not a derived
        # truth summary. Rerender complete sources after every budget eviction.
        nonlocal story_prefix, index_loaded, indexed_evidence, history_index
        if not index_loaded and (history_preselected or len(history) < len(history_rows)):
            # Both candidate windows and total-budget packing trim; generate indexes only when actual records disappear.
            index_loaded = True
            history_index = fact_index() if fact_index is not None else None
        if history_index:
            # The index is a second view of the same originals, not mandatory
            # duplicate evidence. Recompute against retained complete turns so
            # evicting a turn restores its indexed source rather than losing both.
            indexed_evidence = tuple(_actor._remaining_history_evidence(
                history, history_index.get("evidence") or (),
            ))
            compact = json.dumps({**history_index, "evidence": list(indexed_evidence)},
                                 ensure_ascii=False, separators=(",", ":"))
            story_prefix = (
                "当前幕已提交原文索引（历史已裁剪；仅所列原文完整，省略项保持未知；"
                "按回合和来源承接后续变化，不代表任务或完成判定）：\n"
                f"{compact}\n\n最近完整对话："
            )
        # Remove originals only for the same turn/source when retained completely. Recalculate after every eviction,
        # restoring evidence for trimmed history rather than losing both; never deduplicate merely similar wording.
        fitted["story_so_far"] = story_with_evidence(evidence_records)
        staged_references.clear()
        for source, quotes in (("actor_performance", staged_history_quotes),
                               ("committed_player_input", staged_player_history_quotes)):
            for quote in quotes:
                reference = _actor._staged_history_evidence_ref(history, quote, source=source)
                if reference:
                    original = json.dumps({"source": source, "quote": quote},
                                          ensure_ascii=False, separators=(",", ":"))
                    staged_references[original] = json.dumps(
                        {"source": source, "quote_ref": reference},
                        ensure_ascii=False, separators=(",", ":"),
                    )
        if pending_offer_text and original_pacing.count(offer_marker) == 1:
            reference = ""
            if pending_offer_revision is not None:
                for distance, row in enumerate(reversed(history), 1):
                    if (row.get("revision") == pending_offer_revision
                            and pending_offer_text in str(row.get("performance") or "")):
                        reference = ("见 story_so_far 中角色最新的完整原文。" if distance == 1 else
                                     f"见倒数第{distance}个完整回合。")
                        break
            elif history:
                # Legacy offers lack a reliable span. Retain the existing latest-role-only shortcut.
                latest_parts = history[-1].get("segments")
                latest_parts = latest_parts if isinstance(latest_parts, list) else [history[-1]]
                latest_performances = [
                    str(part.get("performance") or "").strip()
                    for part in latest_parts
                    if isinstance(part, Mapping) and part.get("phase") != "previous_scene_tail"
                    and part.get("performance")
                ]
                if latest_performances and pending_offer_text in latest_performances[-1]:
                    reference = "见 story_so_far 中角色最新的完整原文。"
            fitted["pacing"] = (original_pacing.replace(offer_marker, _PENDING_OFFER_PROMPT_LABEL + reference, 1)
                                if reference else original_pacing)

    def drop_previous_scene_tail() -> bool:
        # Prior-scene aftermath is disposable continuity; drop it before sacrificing real current-scene turns under budget pressure.
        for index, row in enumerate(history):
            segments = row.get("segments")
            if not isinstance(segments, list):
                continue
            kept_segments = [
                segment
                for segment in segments
                if not (
                    isinstance(segment, Mapping)
                    and segment.get("phase") == "previous_scene_tail"
                )
            ]
            if len(kept_segments) != len(segments):
                history[index] = {**row, "segments": kept_segments}
                return True
        return False

    def prompt_data() -> dict[str, Any]:
        if not staged_references:
            return fitted
        scene = fitted["current_scene"]
        for original, reference in staged_references.items():
            if scene.count(original) == 1:
                scene = scene.replace(original, reference, 1)
        return {**fitted, "current_scene": scene}

    def tokens() -> int:
        human = human_prefix + render_prompt_context(prompt_data())
        return count_prompt_tokens(human)

    refresh_story()
    if tokens() > max_tokens and drop_previous_scene_tail():
        refresh_story()
    if entry_cause_text and tokens() > max_tokens:
        entry_cause_text = ""
        refresh_story()
    while tokens() > max_tokens and len(history) > 1:
        # Preserve the latest actual record, evicting earlier turns only as complete records.
        history.pop(0)
        refresh_story()
    if evidence_expander is not None and evidence_records:
        evidence_limit = _actor.count_tokens(json.dumps(evidence_records, ensure_ascii=False, separators=(",", ":"))) + _actor.numeric_v2_actor_budget(
            NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE)["evidence_max_tokens"]
        def within_prompt(candidate: Sequence[Mapping[str, Any]]) -> bool:
            # 整份 Human JSON 计量自然包括 story_so_far 的二次转义；试装不改基线字段。
            if _actor.count_tokens(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) > evidence_limit:
                return False
            trial = {**prompt_data(), "story_so_far": story_with_evidence(candidate)}
            return count_prompt_tokens(
                human_prefix + render_prompt_context(trial),
            ) <= max_tokens

        fits = tokens() <= max_tokens
        if fits or within_prompt(()):
            # Keep the original seed on a fitting request, including duplicates
            # carried elsewhere, so retrieval does not gain extra source slots.
            # Otherwise reselect whole originals using the existing priorities;
            # the fixed role, index, latest exchange and current input stay put.
            evidence_records = evidence_expander(evidence_records if fits else (), within_prompt)
            fitted["story_so_far"] = story_with_evidence(evidence_records)
    if tokens() > max_tokens and history_index and fact_index_expander is not None:
        had_evidence = bool(evidence_records)
        # Neither optional view may reserve space while preventing the other
        # selector from fitting even its empty projection.
        evidence_records = ()
        refresh_story()

        def index_within_prompt(candidate: Mapping[str, Any]) -> bool:
            nonlocal history_index
            original = history_index
            try:
                history_index = candidate
                refresh_story()
                return tokens() <= max_tokens
            finally:
                history_index = original
                refresh_story()

        # The index is optional evidence too. Reselect complete originals using
        # the same relevance/correction priorities, measured on the final wire.
        selected_index = fact_index_expander(index_within_prompt)
        if selected_index is not None:
            history_index = selected_index
            refresh_story()
        if had_evidence and evidence_expander is not None and tokens() <= max_tokens:
            evidence_records = evidence_expander((), within_prompt)
            fitted["story_so_far"] = story_with_evidence(evidence_records)
    if tokens() > max_tokens:
        # Recheck the exact final wire even if a selector ignored its predicate.
        # Fixed character data, scene contracts and player input are never truncated.
        raise NumericV2ActorError("numeric_v2_actor_fixed_context_budget_exceeded")
    if retained_player_inputs is not None:
        # Deduplicated evidence is still visible in the complete row or index that replaced it.
        recent_inputs = ((row["revision"], row["player_input"].strip()) for row in history
                         if type(row.get("revision")) is int and row.get("player_input"))
        earlier_inputs = ((row["revision"], row["text"]) for row in (*evidence_records, *indexed_evidence)
                          if row.get("source") == "player_input" and row.get("current_visit") is True
                          and type(row.get("revision")) is int)
        retained_player_inputs[:] = list(dict.fromkeys((*recent_inputs, *earlier_inputs)))
    if diagnostics is not None:
        included_history_revisions = [
            row.get("revision")
            for row in history
            if isinstance(row.get("revision"), int)
        ]
        diagnostics.clear()
        diagnostics.update({
            "budget_tokens": max_tokens,
            "final_tokens": tokens(),
            "fact_index_included": bool(story_prefix),
            "history_included_revisions": included_history_revisions,
            "history_dropped_revisions": [
                revision
                for revision in initial_history_revisions
                if revision not in included_history_revisions
            ],
        })
    return prompt_data()


def _log_prompt_diagnostics(session: ScriptSessionV2, diagnostics: Mapping[str, Any]) -> None:
    """Log packing versions/tokens only, never player text."""  # noqa: DOCSTRING_CJK
    from . import numeric_v2_actor as _actor

    _actor.trace_event("prompt.packed", stage="actor", diagnostics=diagnostics)
    message = (
        "Numeric v2 Actor prompt packing session_id=%s revision=%s "
        "tokens=%s/%s history_in=%s history_drop=%s"
    )
    args = (
        session.session_id,
        session.revision,
        diagnostics.get("final_tokens"),
        diagnostics.get("budget_tokens"),
        diagnostics.get("history_included_revisions"),
        diagnostics.get("history_dropped_revisions"),
    )
    if diagnostics.get("history_dropped_revisions"):
        _actor.logger.info(message, *args)
    else:
        _actor.logger.debug(message, *args)


def _opening_messages(
    engine: NumericV2Engine,
    character_profile: str,
    catgirl_name: str,
    player_address: str,
    player_address_known: bool = True,
    max_tokens: int = 4800,
    retry_hint: str = "",
    condition_narrations_enabled: bool = True,
) -> list[Any]:
    from . import numeric_v2_actor as _actor
    cast = NumericV2CastProjection.from_story(
        engine.story,
        # Author data names the player in third person; unknown nicknames must
        # not become the same 'you' that addresses the Actor in instructions.
        player_name=player_address if player_address_known else "玩家",
        catgirl_name=catgirl_name,
    )
    node = engine.nodes[str(engine.story["start_node_id"])]
    author_entry_choices = "entry_player_inputs" in node["story_beat"]
    opening_beat = _actor._opening_beat_for_actor(cast, node)
    dialogue_policy = str(
        _actor._acting_contract_for_actor(cast, node["story_beat"]).get("dialogue_policy") or "required"
    )
    opening_response = (
        "再由你以可见动作主动回应，不说出对白；"
        if dialogue_policy == "forbidden"
        else "再由你以动作、对白或两者自然回应；"
        if dialogue_policy == "optional"
        else "再由你主动说出第一句；"
    )
    data = {
        "character_name": catgirl_name,
        "opening_phase": True,
        "visible_player_history": [],
        "player_address_state": {
            "known": player_address_known,
            "projection": player_address,
        },
        "story_context": _actor._story_context_for_actor(
            cast,
            engine.story,
            beats=(node["story_beat"],),
        ),
        "current_chapter_title": _actor._chapter_title_for_actor(cast, node),
        "current_story_beat": opening_beat,
        "acting_context": _actor._acting_context(
            engine,
            cast,
            node,
            engine.story["initial_state"]["metrics"],
            character_profile,
            dialogue_policy=dialogue_policy,
        ),
        "instruction": (
            f"这是玩家输入前的公开开场。使用必要的环境或你可见行动建立当下场景，{opening_response}"
            "不得假定玩家已经说话、做出选择或完成无前因的主动行动，不得使用‘你刚才说/做’或同义的隐形前史。"
            "若 opening_scene 同句明确给出可见前因，可以建立玩家受伤、失衡或被外力带动等即时身体结果；"
            "若节点摘要只有玩家台词、决定或无前因主动行为，把它们视为后续可发展的剧情边界，不要在开场代替玩家执行。"
            "你的回应必须由本段旁白能够直接解释，并留下玩家可以自然回应的话头；"
            "话头不得反问玩家来替你确认本次 opening_scene 已经明确建立的状态；不要提前演完本节点。"
            + ("" if author_entry_choices else
               "开场推荐只能使用本次可见开场已经建立的玩家身份、地点、物品、能力和环境事实；"
               "不得把相似但未声明的地点标签、身份判断或状态猜测写成玩家已知事实，也不能要求玩家沿用正文尚未建立的推断。")
        ),
    }
    opening_context = data["acting_context"]
    if opening_situation := _actor._author_entry_situation(opening_context):
        opening_context["current_scene_state"] = opening_situation
    else:
        opening_context.pop("current_scene_state", None)
    system_prompt = _actor.NUMERIC_V2_CONTEXT_READING_INSTRUCTION + _actor._ACTOR_IDENTITY_RULE + _actor._system_prompt(
        catgirl_name=catgirl_name,
        player_address_known=player_address_known,
        phase="opening",
        author_entry_choices=author_entry_choices,
    ) + _actor._hard_boundary_system_instruction(
        list(opening_beat.get("boundaries") or []), phase="opening",
    )
    system_prompt += "\n<本次开场任务>\n" + data.pop("instruction") + "\n</本次开场任务>"
    if opening_context.get("capability_state"):
        system_prompt += "\n" + _actor._CAPABILITY_LABEL_RULE
    if retry_hint:
        system_prompt += "\n本次公开开场必须改写：\n" + prompt_data_block("开场重试反馈", {"retry_hint": retry_hint})
    fixed_note = actor_note(node, None, {"catgirl_name": catgirl_name, "player_address": player_address},
                            player_address_known, project_condition=cast.text,
                            condition_triggers_enabled=condition_narrations_enabled)
    if fixed_note:
        system_prompt += "\n" + fixed_note
    opening_boundary_text = system_prompt
    if "======以下为本轮作者硬边界======" in system_prompt:
        opening_boundary_text += "\n- ".join(prompt_data_block_payload(
            system_prompt, "本轮作者硬边界")["boundaries"])
    # The complete opening boundaries already live in System, as in formal turns.
    # Keep any author rule not actually rendered there; never trim its exceptions.
    for container, field in (
        (opening_beat, "boundaries"),
        (data["acting_context"].get("acting_contract", {}), "forbidden_behaviors"),
        (data["acting_context"].get("character_state", {}), "scene_boundaries"),
    ):
        if field in container:
            container[field] = [text for text in container[field] if text not in opening_boundary_text]
            if not container[field]:
                container.pop(field)
    return _actor._ensure_actor_messages_fit(
        [
            theater_system_message(system_prompt),
            HumanMessage(content=render_prompt_context(data)),
        ],
        max_tokens=max_tokens,
    )
