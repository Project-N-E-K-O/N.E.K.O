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
