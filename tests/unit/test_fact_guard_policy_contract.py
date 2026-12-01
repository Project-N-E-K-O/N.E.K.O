"""Contract matrix for the documented write-side fact-guard policy.

This file intentionally mirrors the keep/drop table in
``docs/architecture/memory-system.md`` instead of extending the guard
implementation.  The final two keep cases pin the documented boundary: a bare
self-label or a wish is outside the guard's explicit-frame scope, so the guard
must not overreach and reject ordinary text.
"""

import pytest

from memory.fact_guard import is_hypothetical_statement


DROP_CASES = [
    ("cjk_roleplay_action", "假装是骑士去保护公主"),
    ("cjk_first_person_conditional", "如果我是猫"),
    ("cjk_subject_before_verb", "我假装是猫"),
    ("cjk_third_person_conditional", "如果他是一只猫"),
    ("cjk_invitation", "我们来假装是猫"),
    ("cjk_quoted_continuation", "“假如塞尔达是用户最喜欢的游戏”，用户会购买Switch。"),
    ("cjk_short_conditional", "我要是猫"),
    ("cjk_speculative_conditional", "万一我是猫"),
    ("cjk_assumption_conditional", "假定我是猫"),
    ("cjk_leading_time_conditional", "明天我要是猫"),
    (
        "english_leading_time_conditional",
        "Tomorrow if I were a cat, I would sleep all day.",
    ),
    ("cjk_unspecified_third_party_role", "如果一个人是猫"),
    ("english_invitation", "Let's pretend to be a cat."),
    ("english_in_character_frame", "In character, Alex pretends to be a cat."),
    ("english_as_if", "Act as if I were a cat."),
    ("english_third_person_roleplay", "He roleplays as a cat."),
    ("english_subjunctive", "Were I a cat, I would sleep all day."),
    ("english_imagining_clause", "Imagining that I am a cat."),
    (
        "english_imagining_scenario",
        "Imagining a scenario where I am a cat.",
    ),
    ("english_if_only", "If only I were a cat."),
    ("english_polite_request", "Can you pretend to be a cat?"),
    ("english_mind_request", "Would you mind pretending to be a cat?"),
    ("cjk_polite_request", "请假装是猫"),
    ("cjk_polite_help_request", "请帮我假装成猫"),
    ("cjk_traditional_polite_request", "請假裝是貓"),
    ("cjk_polite_work_title_request", "请假装是哥哥最喜欢的歌"),
    (
        "cjk_traditional_polite_help_activity_request",
        "請幫忙扮演公主是小明最喜歡的活動",
    ),
    ("english_subjunctive_continuation", "Were I a cat I would sleep all day."),
    ("english_as_if_continuation", "Act as if I were a cat and you were a dog."),
    (
        "english_as_if_second_clause_predicate",
        "Act as if I were a cat and you were a dog that is hungry.",
    ),
    ("cjk_modal_request", "你能假装是猫吗"),
    ("cjk_modal_only_request", "能不能假装是猫"),
    ("cjk_modal_habit_question", "能扮演公主是小明的特点吗"),
    ("cjk_modal_request_purpose", "可以扮演公主让我看看。"),
    ("cjk_care_first_person_reject", "如果我明天有空，提醒我去图书馆"),
    ("cjk_care_deque_reject", "如果我的确有空，提醒我去图书馆"),
    (
        "cjk_care_deque_diagnosis_verb",
        "如果我的确诊断错了，提醒我重新检查。",
    ),
    ("cjk_care_time_word_reject", "如果明天我有空，提醒我去图书馆"),
    ("cjk_care_time_word_absent_reject", "如果有一天我不在了，提醒他照顾猫"),
    ("cjk_care_zero_width_role", "如果变成公主，要穿裙子"),
    ("cjk_care_zero_width_role_plain", "如果是猫，要多睡觉"),
    ("cjk_ability_pronoun_object", "可以扮演猫让我开心一下"),
    ("cjk_other_locale_delusion", "妄想：我是猫"),
    ("english_in_character_no_comma", "In character Alex is a knight."),
    ("english_pretend_bare_target", "Pretend to be my girlfriend."),
    ("english_pretend_adjective_target", "Pretend to be a cute cat."),
    ("english_pretend_trailing_clause", "Pretend to be a cat for a while."),
    ("english_pretend_progressive", "You are pretending to be a cat."),
    ("english_pretend_progressive_third", "She is pretending to be a cat."),
    (
        "english_pretend_progressive_named",
        "Now you are pretending to be a cat named Tom.",
    ),
    (
        "english_as_if_contrast_question",
        "Acting as if I were a cat, not a dog, can help Alex relax?",
    ),
    (
        "english_as_if_modal_inversion_request",
        "Act as if I were a cat, not a dog, can you meow, please?",
    ),
    (
        "english_as_if_activity_modal_inversion_request",
        "Acting as if I were a cat and meowing can you meow, please.",
    ),
    (
        "english_as_if_activity_name_inversion_request",
        "Acting as if I were a cat and meowing can Alex meow, please.",
    ),
    (
        "english_as_if_activity_comma_request_tail",
        "Acting as if I were a cat and meowing is fun, please?",
    ),
    (
        "english_as_if_activity_period_request_tail",
        "Acting as if I were a cat and meowing is fun. Now act like a dog.",
    ),
    (
        "english_roleplay_modal_inversion_request",
        "Roleplay as a cat can you meow, please.",
    ),
    (
        "english_roleplay_name_inversion_request",
        "Roleplay as a cat can Alex meow, please.",
    ),
    (
        "english_roleplay_comma_request_tail",
        "Roleplay as a cat is Alex and Sam's dog hungry, please?",
    ),
    (
        "english_roleplay_comma_newline_request_tail",
        "Roleplay as a cat is Alex and Sam's dog hungry, can you\nanswer?",
    ),
    (
        "english_roleplay_period_request_tail",
        "Roleplay as a cat is fun. Can you meow, please?",
    ),
    (
        "english_roleplay_question_tail",
        "Roleplay as a cat is fun. Alex asks why?",
    ),
    (
        "english_roleplay_hyphenated_tail",
        "Roleplay as a cat is fun. Now role-play as a dog.",
    ),
    (
        "english_roleplay_gerund_tail",
        "Roleplay as a cat is fun. Now roleplaying as a dog.",
    ),
    (
        "english_as_if_copula_inversion_request",
        "Act as if I were a cat, not a dog, are you listening, please?",
    ),
    (
        "english_pretending_copula_inversion_request",
        "Pretending that he is a cat, not a dog, are you listening, please?",
    ),
    (
        "english_pretending_modal_inversion_request",
        "Pretending that he is a cat, not a dog, can you meow, please?",
    ),
    (
        "english_pretending_copula_inversion_double_space",
        "Pretending that he is a cat, not a dog, are  you listening, please?",
    ),
    (
        "english_pretending_copula_inversion_tab",
        "Pretending that he is a cat, not a dog, are\tyou listening, please?",
    ),
    (
        "english_pretending_copula_name_inversion_request",
        "Pretending that he is a cat, not a dog, is Alex happy, please.",
    ),
    (
        "english_pretending_comma_request_tail",
        "Pretending that he is a cat, not a dog, is fun, please?",
    ),
    (
        "english_pretending_comma_newline_request_tail",
        "Pretending that he is a cat, not a dog, is fun,\nplease?",
    ),
    (
        "english_pretending_period_request_tail",
        "Pretending that he is a cat, not a dog, is fun. Please meow.",
    ),
    (
        "english_roleplay_copula_name_inversion_request",
        "Roleplay as a cat is Alex happy, please.",
    ),
    (
        "english_act_copula_inversion_request",
        "Acting as a cat, not a dog, are you listening, please?",
    ),
    (
        "english_act_comma_request_tail",
        "Act as a cat, not a dog, is fun, right?",
    ),
    ("english_cosplay", "Cosplay as a cat."),
    ("english_in_character_as", "In character as a cat, Alex meows."),
    (
        "english_named_pretend_request",
        "Pretend to be a cat named Tom.",
    ),
    ("english_pronoun_copula", "Pretend you are a cat."),
    ("other_locale_conditional", "もし私が猫なら、ずっと眠る。"),
]


KEEP_CASES = [
    ("cjk_work_assertion", "假装是哥哥最喜欢的歌"),
    ("cjk_habit_anchor_yizhi", "假装睡觉是小明的习惯之一"),
    ("cjk_habit_anchor_yizhi_play", "扮演公主是小明的爱好之一"),
    ("cjk_habit_anchor_le", "装作没听见是小明的老毛病了"),
    ("cjk_habit_anchor_ascii_period", "假装睡觉是小明的习惯."),
    ("cjk_title_shaped_preference", "假如爱有天意是用户最喜欢的电影"),
    ("cjk_care_instruction", "如果小明感到焦虑，提醒他深呼吸"),
    ("cjk_care_possessive", "如果你的猫生病了，提醒用户带它去医院。"),
    ("cjk_care_first_person_possessive", "我的猫生病了，提醒我带它去医院。"),
    (
        "cjk_care_diagnosis_possessive",
        "如果我的确诊报告出来了，提醒我预约复诊。",
    ),
    (
        "cjk_care_diagnosis_possessive_traditional",
        "如果我的確診報告出來了，提醒我預約複診。",
    ),
    (
        "cjk_care_plural_possessive_we",
        "如果我们的猫生病了，提醒用户带它去医院。",
    ),
    (
        "cjk_care_plural_possessive_you",
        "如果你们的猫生病了，提醒用户带它去医院。",
    ),
    (
        "cjk_care_plural_possessive_zanmen",
        "如果咱们的猫生病了，提醒我们带它去医院。",
    ),
    ("cjk_care_pet_illness", "如果她的猫生病了，小明会很担心"),
    ("cjk_care_apology", "如果妈妈生气了，小明会道歉"),
    ("cjk_care_child_fever", "如果孩子发烧了，用户会带他去医院"),
    ("cjk_care_visitor", "如果朋友来访，小明会做饭"),
    ("cjk_care_allergy", "如果一个人对花生过敏，提醒他避免花生"),
    ("cjk_joke_habit", "开玩笑是小明的日常"),
    ("cjk_story_character_preference", "故事里的主角是小明最喜欢的角色"),
    ("cjk_story_cat_memory", "故事中的猫让小明想起了小时候"),
    ("cjk_script_lines", "剧本里的台词小明都会背"),
    ("cjk_paranoia_health", "妄想症让小明很困扰"),
    ("cjk_delusion_word", "妄想是小明最讨厌的词"),
    ("cjk_imagination_future", "想像中的未來讓小明很興奮"),
    ("cjk_roles_habit", "会扮演很多角色是小明的特点"),
    ("cjk_roles_strength", "能扮演很多角色是小明的优势"),
    ("cjk_princess_activity", "可以扮演公主让小明很开心"),
    ("cjk_ordinary_preference", "用户喜欢喝咖啡"),
    ("cjk_plain_plan_with_time", "明天用户要去跑步"),
    ("english_activity_assertion", "Roleplay as a cat is fun."),
    (
        "english_habitual_pretend_when",
        "She pretends to be asleep when her mom calls.",
    ),
    (
        "english_habitual_pretend_around",
        "He pretends to be fine around his parents.",
    ),
    (
        "english_in_character_creation",
        "In character creation, Alex prefers elves.",
    ),
    ("english_in_character_design", "In character design, Alex likes cats."),
    (
        "english_progressive_pretend",
        "She is pretending to be asleep.",
    ),
    ("english_past_progressive_pretend", "He was pretending to be fine."),
    (
        "english_pretend_in_context",
        "She pretends to be a cat in the school play.",
    ),
    (
        "english_habitual_pretend_meetings",
        "They pretend to be busy during meetings.",
    ),
    (
        "english_progressive_pretend_multi_space",
        "She is  pretending to be asleep.",
    ),
    (
        "english_first_person_progressive_pretend",
        "I am pretending to be asleep.",
    ),
    (
        "english_first_person_progressive_pretend_multi_space",
        "I am  pretending to be asleep.",
    ),
    (
        "english_first_person_progressive_pretend_tab",
        "I am\tpretending to be asleep.",
    ),
    (
        "english_progressive_pretend_tab",
        "She is\tpretending to be asleep.",
    ),
    (
        "english_imagining_activity_assertion",
        "Imagining a cat helps Alex relax.",
    ),
    (
        "english_imagining_complete_activity",
        "Imagining that I am a cat is fun.",
    ),
    (
        "english_activity_then_genre_preference",
        "Roleplay as a cat is fun. Role-playing games are Alex's favorite genre.",
    ),
    (
        "english_activity_then_roleplay_activity",
        "Roleplay as a cat is fun. Role-playing as a dog helps Alex relax.",
    ),
    (
        "english_activity_coordinated_possessive",
        "Roleplaying as a cat is Alex and Sam's favorite game.",
    ),
    (
        "english_activity_coordinated_possessive_curly",
        "Roleplaying as a cat is Alex and Sam’s favorite game.",
    ),
    (
        "english_roleplay_modal_activity_assertion",
        "Roleplay as a cat can help Alex relax.",
    ),
    ("cjk_polite_activity_assertion", "幫忙扮演公主是小明最喜歡的活動"),
    ("cjk_modal_habit_assertion", "能扮演公主是小明的特点"),
    (
        "english_as_if_activity_assertion",
        "Acting as if I were a cat and meowing is fun.",
    ),
    (
        "english_as_if_modal_activity_assertion",
        "Acting as if I were a cat and meowing can help Alex relax.",
    ),
    (
        "english_as_if_adverb_activity_assertion",
        "Acting as if I were a cat and quietly meowing is fun.",
    ),
    (
        "english_as_if_commas_activity_assertion",
        "Acting as if I were a cat, and meowing is fun.",
    ),
    (
        "english_as_if_intensified_adverb_activity_assertion",
        "Acting as if I were a cat and very quietly meowing is fun.",
    ),
    (
        "english_as_if_contrast_assertion",
        "Acting as if I were a cat, not a dog, is fun.",
    ),
    (
        "english_as_if_modal_contrast_assertion",
        "Acting as if I were a cat, not a dog, can help Alex relax.",
    ),
    (
        "english_as_if_pronoun_object_assertion",
        "Acting as if I were a cat, not a dog, makes you happy.",
    ),
    (
        "english_as_if_pronoun_object_helps_assertion",
        "Acting as if I were a cat, not a dog, helps you relax.",
    ),
    (
        "english_act_contrast_pronoun_object_assertion",
        "Acting as a cat, not a dog, makes you happy.",
    ),
    (
        "english_pretending_contrast_modal_assertion",
        "Pretending that he is a cat, not a dog, can help Alex relax.",
    ),
    (
        "english_pretending_contrast_pronoun_object_assertion",
        "Pretending that he is a cat, not a dog, makes you happy.",
    ),
    (
        "english_pretending_contrast_pronoun_object_double_space",
        "Pretending that he is a cat, not a dog, makes  you happy.",
    ),
    (
        "english_pretending_contrast_modal_double_space",
        "Pretending that he is a cat, not a dog, can  help Alex relax.",
    ),
    (
        "english_pretend_contrast_modal_assertion",
        "Pretend that he is a cat, not a dog, can help Alex relax.",
    ),
    ("english_complete_assertion", "Pretend I am a cat is fun."),
    ("english_as_if_assertion", "Act as if I were a cat is fun."),
    ("english_conditional_fact", "If Alex eats peanuts, he gets hives."),
    ("cjk_non_roleplay_preference", "用户假装喜欢猫"),
    ("english_bare_self_label_out_of_scope", "I am a cat."),
    ("english_wish_out_of_scope", "I wish I were a cat."),
]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("case_id", "text"), DROP_CASES, ids=[c[0] for c in DROP_CASES]
)
def test_documented_drop_cases(case_id: str, text: str) -> None:
    assert is_hypothetical_statement(text) is True, case_id


@pytest.mark.unit
@pytest.mark.parametrize(
    ("case_id", "text"), KEEP_CASES, ids=[c[0] for c in KEEP_CASES]
)
def test_documented_keep_cases(case_id: str, text: str) -> None:
    assert is_hypothetical_statement(text) is False, case_id
