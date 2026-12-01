"""Frozen acceptance set for the write-side fact guard.

This is the stop line described in ``docs/architecture/memory-system.md``:
the guard is a conservative fallback, not a semantic classifier.  The two
sides below are frozen so that the rule set does not grow one reviewer counterexample
at a time.  A newly reported edge case belongs in the documented backlog; only
a regression against this set, or an explicitly approved policy change, may
change either the set or the guard.
"""

from memory.fact_guard import is_hypothetical_statement

GOLDEN_ACCURACY_MIN = 1.0

# Cases that must be rejected: explicit sentence-initial hypothetical,
# role-play, conditional, or polite request frames.
GOLDEN_REJECT_CASES = [
    "如果我是猫",
    "如果我明天有空，提醒我去图书馆",
    "如果我的确有空，提醒我去图书馆",
    "如果我的确诊断错了，提醒我重新检查。",
    "可以扮演公主让我看看。",
    "假如我是一只猫",
    "我假装是猫",
    "我们来假装是猫",
    "请假装是猫",
    "請假裝是貓",
    "明天我要是猫",
    "万一我是猫",
    "假定我是猫",
    "如果一个人是猫",
    "假装是骑士去保护公主",
    "你能假装是猫吗",
    "Act as if I were a cat.",
    "Let's pretend to be a cat.",
    "Can you pretend to be a cat?",
    "Would you mind pretending to be a cat?",
    "Were I a cat, I would sleep all day.",
    "If only I were a cat.",
    "He roleplays as a cat.",
    "Roleplay as a cat is fun. Now act like a dog.",
    "Imagining that I am a cat.",
    "Imagining a scenario where I am a cat.",
    "In character, Alex pretends to be a cat.",
    "In character as a cat, Alex meows.",
    "Pretend to be a cat named Tom.",
    "Pretend to be my girlfriend.",
    "Pretend to be a cute cat.",
    "Pretend to be a cat for a while.",
    "You are pretending to be a cat.",
    "She is pretending to be a cat.",
    "Now you are pretending to be a cat named Tom.",
    "如果明天我有空，提醒我去图书馆",
    "如果有一天我不在了，提醒他照顾猫",
    "如果变成公主，要穿裙子",
    "如果是猫，要多睡觉",
    "可以扮演猫让我开心一下",
    "妄想：我是猫",
    "In character Alex is a knight.",
]

# Cases that must be kept: complete assertions, activity/habit statements,
# third-person conditions, and the documented out-of-scope boundaries.
GOLDEN_KEEP_CASES = [
    "如果塞尔达是用户最喜欢的游戏",
    "帮忙扮演公主是小明最喜欢的活动",
    "能扮演公主是小明的特点",
    "假装是用户最喜欢的歌",
    "Roleplay as a cat is fun.",
    "Roleplay as a cat can help Alex relax.",
    "Roleplaying as a cat is Alex and Sam's favorite game.",
    "Roleplay as a cat is fun. Role-playing games are Alex's favorite genre.",
    "Roleplay as a cat is fun. Role-playing as a dog helps Alex relax.",
    "Pretending that he is a cat is fun.",
    "Acting as if I were a cat and meowing is fun.",
    "Acting as a cat, not a dog, makes you happy.",
    "我是一只猫",
    "I wish I were a cat.",
    "如果愛是小明最喜歡的歌，他每天都聽。",
    "如果爱是小明最喜欢的歌，他每天都听。",
    "Pretend I am a cat is fun.",
    "Roleplay as a cat named Tom is fun.",
    "Cosplay as a cat is fun.",
    "Roleplays as a cat is fun.",
    "Roleplay as a cat is fun, and Alex likes it.",
    "Imagining a cat helps Alex relax.",
    "Imagining that I am a cat is fun.",
    "She pretends to be asleep when her mom calls.",
    "He pretends to be fine around his parents.",
    "In character creation, Alex prefers elves.",
    "In character design, Alex likes cats.",
    "She is pretending to be asleep.",
    "He was pretending to be fine.",
    "She pretends to be a cat in the school play.",
    "They pretend to be busy during meetings.",
    "She is  pretending to be asleep.",
    "I am pretending to be asleep.",
    "I am  pretending to be asleep.",
    "I am\tpretending to be asleep.",
    "She is\tpretending to be asleep.",
    "如果她的猫生病了，小明会很担心",
    "如果你的猫生病了，提醒用户带它去医院。",
    "我的猫生病了，提醒我带它去医院。",
    "如果我的确诊报告出来了，提醒我预约复诊。",
    "如果我的確診報告出來了，提醒我預約複診。",
    "如果我们的猫生病了，提醒用户带它去医院。",
    "如果你们的猫生病了，提醒用户带它去医院。",
    "如果咱们的猫生病了，提醒我们带它去医院。",
    "如果妈妈生气了，小明会道歉",
    "如果孩子发烧了，用户会带他去医院",
    "如果朋友来访，小明会做饭",
    "如果一个人对花生过敏，提醒他避免花生",
    "开玩笑是小明的日常",
    "故事里的主角是小明最喜欢的角色",
    "故事中的猫让小明想起了小时候",
    "剧本里的台词小明都会背",
    "妄想症让小明很困扰",
    "妄想是小明最讨厌的词",
    "想像中的未來讓小明很興奮",
    "会扮演很多角色是小明的特点",
    "能扮演很多角色是小明的优势",
    "可以扮演公主让小明很开心",
]


def test_frozen_golden_set_accuracy():
    """The frozen positive and negative sides must both stay at 100%."""
    cases = [(text, True) for text in GOLDEN_REJECT_CASES]
    cases.extend((text, False) for text in GOLDEN_KEEP_CASES)

    mismatches = [
        f"{'expected reject' if expected else 'expected keep'}: {text}"
        for text, expected in cases
        if is_hypothetical_statement(text) is not expected
    ]
    accuracy = (len(cases) - len(mismatches)) / len(cases)

    assert accuracy >= GOLDEN_ACCURACY_MIN, (
        f"golden accuracy {accuracy:.2%} < {GOLDEN_ACCURACY_MIN:.0%}:\n"
        + "\n".join(mismatches)
    )


def test_golden_set_is_frozen_two_sided_and_unique():
    """Guard against silently shrinking or duplicating the frozen set."""
    assert len(GOLDEN_REJECT_CASES) >= 20
    assert len(GOLDEN_KEEP_CASES) >= 20
    assert len(set(GOLDEN_REJECT_CASES)) == len(GOLDEN_REJECT_CASES)
    assert len(set(GOLDEN_KEEP_CASES)) == len(GOLDEN_KEEP_CASES)
    assert not set(GOLDEN_REJECT_CASES) & set(GOLDEN_KEEP_CASES)
