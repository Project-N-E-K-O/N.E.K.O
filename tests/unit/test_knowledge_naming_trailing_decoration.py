"""Naming a card whose name is followed by a tilde or an emoji.

A Latin or digit word glued to a symbol is left out of naming, so that
"c++", "C#", ".net" and "AT&T" are not the names left when the symbol is
dropped. A tilde or an emoji after a word is no part of a name, though: it
decorates the end of a word or sentence. These tests pin that such a word is
named as if the decoration were not there, and that everything the symbol
rule protects stays as it was.
"""

from __future__ import annotations

import pytest

from services.knowledge import text as knowledge_text
from services.knowledge.retrieval import named_in_text, names_in_query
from services.knowledge.store import StoredEntry
from tests.knowledge_fixtures import _import, _pack, _started

pytestmark = pytest.mark.unit

FULLWIDTH_TILDE = chr(0xFF5E)
WAVE_DASH = chr(0x301C)
JOY = chr(0x1F602)
SMILE = chr(0x1F60A)
HEART = chr(0x2764) + chr(0xFE0F)            # with its variation selector
THUMBS_UP = chr(0x1F44D) + chr(0x1F3FB)      # with a skin tone
FAMILY = chr(0x1F468) + chr(0x200D) + chr(0x1F469) + chr(0x200D) + chr(0x1F467)  # joined by ZWJ
SPARKLES = chr(0x2728)
STAR = chr(0x2B50)
NOTE = chr(0x266A)
SHARP, FLAT, NATURAL = chr(0x266F), chr(0x266D), chr(0x266E)
HEAVY_PLUS, HEAVY_MINUS, HEAVY_DIVIDE, HEAVY_TIMES = chr(0x2795), chr(0x2796), chr(0x2797), chr(0x2716)
VS16 = chr(0xFE0F)                            # draws the symbol before it as an emoji
FEMALE, MALE = chr(0x2640), chr(0x2642)
# A gender sign joined into an emoji by the zero-width joiner.
SHRUGGING_WOMAN = chr(0x1F937) + chr(0x200D) + FEMALE + VS16
RAISING_HAND_MAN = chr(0x1F64B) + chr(0x200D) + MALE + VS16
WAVY_DASH = chr(0x3030)
WHITE_STAR, BLACK_STAR = chr(0x2606), chr(0x2605)
# Emoji outside the emoji blocks: drawn as text unless VS16 follows ...
STOPWATCH = chr(0x23F1) + VS16
PLAY = chr(0x25B6) + VS16
LEFT_RIGHT = chr(0x2194) + VS16
# ... or drawn as emoji by default.
HOURGLASS = chr(0x231B)
ALARM = chr(0x23F0)
# A black flag and the tag characters that make it England's.
ENGLAND = chr(0x1F3F4) + "".join(map(chr, (0xE0067, 0xE0062, 0xE0065, 0xE006E, 0xE0067, 0xE007F)))
# Emoji whose base NFKC turns into letters or punctuation before naming
# sees them, leaving the selector behind.
INFORMATION = chr(0x2139) + VS16              # becomes "i"
CIRCLED_M = chr(0x24C2) + VS16                # becomes "m"
TRADE_MARK = chr(0x2122) + VS16               # becomes "tm"
DOUBLE_BANG = chr(0x203C) + VS16              # becomes "!!"
KEYCAP_ONE = "1" + VS16 + chr(0x20E3)


def _stored(title, *, alias=(), recognition=()):
    return StoredEntry(
        entry_id=1, pack_id="p", title=title,
        terms={"alias": list(alias), "recognition": list(recognition)},
        tags=[], summary="", content="", disabled=False,
    )


def _passive(text, title):
    """The passive rule with the shipped minimum name lengths."""
    return named_in_text(text, _stored(title), min_cjk_chars=2, min_latin_chars=3)


# ── the shapes this is about: a word, then a tilde or an emoji ──────

@pytest.mark.parametrize(
    "text, title",
    [
        ("666~", "666"),
        ("yyds~", "yyds"),
        ("I love python~", "Python"),
        ("yyds" + JOY, "yyds"),
        ("666" + FULLWIDTH_TILDE, "666"),
        ("yyds" + WAVE_DASH, "yyds"),
        ("yyds~~~", "yyds"),
        ("yyds" + JOY + JOY + JOY, "yyds"),
        ("yyds~" + JOY, "yyds"),
        ("yyds" + HEART, "yyds"),
        ("yyds" + THUMBS_UP, "yyds"),
        ("yyds" + FAMILY, "yyds"),
        ("yyds" + SPARKLES, "yyds"),
        ("yyds" + STAR, "yyds"),
        ("yyds" + NOTE, "yyds"),
        ("I love python" + STOPWATCH, "Python"),
        ("yyds" + PLAY, "yyds"),
        ("yyds" + HOURGLASS, "yyds"),
        ("yyds" + ENGLAND, "yyds"),
        ("I love python" + DOUBLE_BANG, "Python"),
        ("yyds" + SHRUGGING_WOMAN, "yyds"),
        ("I love python" + WAVY_DASH + VS16, "Python"),
        ("yyds" + WAVY_DASH, "yyds"),
        # A star after a word decorates it; dropping it makes no other name.
        ("yyds" + WHITE_STAR, "yyds"),
        ("yyds" + BLACK_STAR, "yyds"),
        ("python" + SMILE + " is fun", "Python"),
        ("python~ is fun", "Python"),
        ("trip to new york~", "New York"),
        ("use node.js~", "Node.js"),
        ("re:zero~", "Re:Zero"),
        ("x-ray" + JOY, "X-ray"),
    ],
)
def test_a_word_followed_by_a_tilde_or_an_emoji_is_named(text, title):
    assert _passive(text, title) is True


@pytest.mark.parametrize(
    "text, title",
    [
        ("这波操作666~", "666"),
        ("他真的是yyds~", "yyds"),
        ("他真的是yyds" + JOY, "yyds"),
        ("这波操作666" + JOY, "666"),
        ("我最近在学python~", "Python"),
        ("我最近在学python" + FULLWIDTH_TILDE, "Python"),
        ("今日やったのはminecraft" + WAVE_DASH, "Minecraft"),
        ("他真的是yyds~太强了", "yyds"),                 # the sentence goes on
        ("我玩了minecraft" + SMILE + "，真好玩", "Minecraft"),
        ("这波操作666~~~哈哈哈", "666"),
        ("我在学c++和python~", "Python"),
        ("我最近在学python" + STOPWATCH, "Python"),
        ("这波操作666" + ALARM, "666"),
        ("他真的是yyds" + ENGLAND, "yyds"),
        ("他真的是yyds" + RAISING_HAND_MAN, "yyds"),
        ("这波操作666" + WAVY_DASH, "666"),
    ],
)
def test_such_a_word_is_named_inside_a_sentence_without_spaces(text, title):
    assert _passive(text, title) is True


@pytest.mark.parametrize(
    "text, title",
    [
        # The decoration may sit on either side of the word's own closing
        # punctuation, bracket or quote.
        ("I love python~!", "Python"),
        ("I love python!~", "Python"),
        ("I love python?" + JOY, "Python"),
        ("Shut up and take my money!~", "Shut up and take my money"),
        ('I love "python"~', "Python"),
        ('I love "python~"', "Python"),
        ("I love (python" + JOY + ")", "Python"),
        ("他真的是yyds~！", "yyds"),
        ("他真的是“yyds~”", "yyds"),
        ("我在看《minecraft~》", "Minecraft"),
    ],
)
def test_the_decoration_may_come_before_or_after_closing_punctuation(text, title):
    assert _passive(text, title) is True


def test_the_query_rule_names_such_a_word_too():
    # No minimum length there, so a two-letter name counts as well.
    assert names_in_query("ai~", _stored("AI")) is True
    assert names_in_query("tell me about python~", _stored("Python")) is True
    assert names_in_query("tell me about python" + STOPWATCH, _stored("Python")) is True
    assert names_in_query("tell me about python" + ENGLAND, _stored("Python")) is True


def test_a_dropped_decoration_separates_words_as_punctuation_does():
    # "new, york" and "new <emoji> york" name the phrase; so does this.
    assert names_in_query("new, york", _stored("New York")) is True
    assert names_in_query("new~ york", _stored("New York")) is True
    assert names_in_query("我在b，站看的", _stored("B站")) is True
    assert names_in_query("我在b~站看的", _stored("B站")) is True


# ── protections: a name with a symbol is not the name without it ────

@pytest.mark.parametrize(
    "text, title",
    [
        ("c++~", "C"),
        ("I love c++~", "C"),
        ("I love c++" + JOY, "C"),
        ("c#~", "C"),
        ("C#" + JOY + " is hard", "C"),
        ("c" + SHARP + "~", "C"),
        (".net~", "NET"),
        ("learning .net~", "NET"),
        ("at&t~", "AT"),
        ("at&t~", "T"),
        ("is AT&T" + JOY + " a carrier?", "AT"),
        ("mail john@gmail.com~", "Gmail"),
        ("mail john@gmail.com~", "com"),
        ("$5~", "5"),
        ("who is lil'~", "Lil"),
        ("'tis~", "Tis"),
        ("c++tutorial~", "C"),
        ("c++tutorial~", "Tutorial"),
        ("我在学c++~", "C"),
        ("我在学c++" + JOY, "C"),
        ("我用c#~", "C"),
        ("我在学c++17~", "17"),
        ("我用的是.net~", "NET"),
        ("我用的是，.net~", "NET"),
        ("我在用“.net~”", "NET"),
        ("信号最差的是at&t~", "AT"),
        ("信号最差的是at&t" + JOY, "T"),
        ("我的邮箱是john@gmail.com" + JOY, "Gmail"),
        ("他是lil'~", "Lil"),
    ],
)
def test_symbol_names_are_not_the_plain_names_when_decorated(text, title):
    assert names_in_query(text, _stored(title)) is False


@pytest.mark.parametrize(
    "text, title",
    [
        # The accidentals share a block with emoji, but they make a name.
        ("I play c" + SHARP, "C"),
        ("I play b" + FLAT, "B"),
        ("I play b" + NATURAL, "B"),
        ("我会弹c" + SHARP, "C"),
        # So do the heavy arithmetic signs: "c++" written with emoji.
        ("I love c" + HEAVY_PLUS + HEAVY_PLUS, "C"),
        ("我在学c" + HEAVY_PLUS + HEAVY_PLUS, "C"),
        ("a" + HEAVY_MINUS, "A"),
        ("a" + HEAVY_DIVIDE, "A"),
        ("a" + HEAVY_TIMES, "A"),
        # So do the gender signs: Nidoran with either is not plain Nidoran.
        ("I caught nidoran" + MALE, "Nidoran"),
        ("I caught nidoran" + FEMALE, "Nidoran"),
        ("我抓到了nidoran" + MALE, "Nidoran"),
        ("I caught nidoran" + FEMALE + VS16, "Nidoran"),
        # Drawn as emoji, they still do.
        ("I play c" + SHARP + VS16, "C"),
        ("a" + HEAVY_TIMES + VS16, "A"),
        ("I love c" + HEAVY_PLUS + VS16 + HEAVY_PLUS + VS16, "C"),
        # An ASCII symbol is never drawn as an emoji, whatever follows it.
        ("I love c+" + VS16 + "+" + VS16, "C"),
        ("我在学c+" + VS16 + "+" + VS16, "C"),
        # Nor is a symbol outside the emoji blocks without VS16.
        ("I love python" + chr(0x23F1), "Python"),
        ("这波操作666" + chr(0x25B6), "666"),
        # Other symbols after a word still glue to it.
        ("I love python+", "Python"),
        ("I love python#", "Python"),
        ("I love python*", "Python"),
        ("I love python=", "Python"),
        ("I love python^_^", "Python"),
        ("这波操作666%", "666"),
        ("这波操作666°", "666"),
        ("这波操作666+", "666"),
        ("他真的是yyds^_^", "yyds"),
        ("他真的是yyds——", "yyds"),
        # A decoration followed by one of those is still followed by it.
        ("I love python~+", "Python"),
        ("他真的是yyds~#", "yyds"),
    ],
)
def test_other_symbols_after_a_word_still_glue_to_it(text, title):
    assert names_in_query(text, _stored(title)) is False


@pytest.mark.parametrize(
    "text, title",
    [
        # Between two words a tilde is a range or a joint, not a decoration.
        ("python~java", "Python"),
        ("python~java", "Java"),
        ("python~java", "PythonJava"),              # nor do the two join
        ("大概3~5个", "35"),
        ("python" + JOY + "java", "Python"),
        # A flag is one decoration with its tag characters, so this one is
        # between the words too.
        ("python" + ENGLAND + "java", "Python"),
        ("python" + ENGLAND + "java", "Java"),
        ("python" + ENGLAND + "java", "Python Java"),
        ("我学了python" + ENGLAND + "java", "Java"),
        ("python" + STOPWATCH + "java", "Java"),
        ("100~200元", "100"),
        ("100~200元", "200"),
        ("大概3~5个", "3"),
        ("new~york", "New York"),
        ("我玩了minecraft~python也学了", "Minecraft"),
        ("我玩了minecraft~python也学了", "Python"),
        # In front of a word it stays glued, as before.
        ("~python", "Python"),
        (JOY + "python is fun", "Python"),
        ("I love " + JOY + "python", "Python"),
        ("今天好开心" + SMILE + "minecraft真好玩", "Minecraft"),
        ("我好了~python", "Python"),
        ('~"python"', "Python"),
        ("~python~", "Python"),
    ],
)
def test_a_decoration_between_words_or_in_front_of_one_is_left_as_it_was(text, title):
    assert names_in_query(text, _stored(title)) is False


@pytest.mark.parametrize(
    "text, title",
    [
        # Dropping the selector left behind would make a word nobody typed.
        ("I love python" + INFORMATION, "PythonI"),
        ("I love python" + CIRCLED_M, "PythonM"),
        ("I love python" + TRADE_MARK, "PythonTM"),
        ("我在学python" + INFORMATION, "PythonI"),
        ("我在学python" + CIRCLED_M, "PythonM"),
        ("他真的是yyds" + KEYCAP_ONE, "yyds1"),
        ("他真的是yyds" + KEYCAP_ONE, "yyds"),
        # Nor is the word before them named: as on main, normalization has
        # already glued them to it as letters.
        ("I love python" + INFORMATION, "Python"),
        ("我在学python" + CIRCLED_M, "Python"),
    ],
)
def test_an_emoji_normalized_into_letters_makes_no_new_name(text, title):
    assert names_in_query(text, _stored(title)) is False


def test_a_short_name_still_needs_the_whole_message():
    assert _passive("猫~", "猫") is False
    assert _passive("ai~", "AI") is False
    assert _passive("我家有只猫~", "猫") is False
    assert _passive("ai" + JOY + " is cool", "AI") is False


def test_a_phrase_still_cannot_span_what_is_left_out():
    assert names_in_query("new c++~ york", _stored("New York")) is False
    assert names_in_query("海底捞c++~火锅", _stored("海底捞 火锅")) is False
    assert names_in_query("海底捞x" + JOY + "火锅", _stored("海底捞 火锅")) is False
    assert names_in_query("我好~了", _stored("我好了")) is False
    assert names_in_query("我好" + JOY + "了", _stored("我好了")) is False


def test_a_symbol_name_followed_by_a_decoration_is_not_named():
    # Left as it was: names that keep their symbols are matched as written,
    # with nothing glued to either side.
    assert names_in_query("I love c++~", _stored("C++")) is False
    assert names_in_query("I love c++ ~", _stored("C++")) is True


# ── common shapes without a decoration: nothing changes ─────────────

@pytest.mark.parametrize(
    "text, title, expected",
    [
        ("Tell me about Python", "Python", True),
        ("I love python today", "Python", True),
        ("I love python!", "Python", True),
        ('What is "Python"?', "Python", True),
        ("(python)", "Python", True),
        ("I love python ~", "Python", True),
        ("I love python " + JOY, "Python", True),
        ("learning javascript", "Java", False),
        ("c++ tutorial", "Tutorial", True),
        ("c++ tutorial", "C", False),
        (".net core", "Core", True),
        (".net core", "NET", False),
        ("is AT&T a carrier?", "Carrier", True),
        ("is AT&T a carrier?", "AT", False),
        ("use node.js daily", "Node.js", True),
        ("trip to new york", "New York", True),
        ("new c++ york", "New York", False),
        ("3-5 days", "3", True),
        ("这波操作666", "666", True),
        ("他真的是yyds", "yyds", True),
        ("他真的是yyds！", "yyds", True),
        ("我在学c++呢", "C", False),
        ("我在学c++呢", "C++", False),               # glued to CJK text: left as it was
        ("我在学 c++ 呢", "C++", True),
        ("我用.net开发~", "NET", False),
        # A symbol after the word's own closing punctuation or bracket was
        # already set aside, whatever the symbol.
        ("我在看《minecraft》^_^", "Minecraft", True),
        ("他真的是yyds！^_^", "yyds", True),
        ("^_^《minecraft》真好玩", "Minecraft", True),
        ("我在看《minecraft》~", "Minecraft", True),
        ("~《minecraft》真好玩", "Minecraft", True),
    ],
)
def test_shapes_without_a_trailing_decoration_behave_as_before(text, title, expected):
    assert names_in_query(text, _stored(title)) is expected


# ── what counts as a decoration ─────────────────────────────────────

@pytest.mark.parametrize(
    "value, expected",
    [
        ("python~", "python"),
        ("python~~~", "python"),
        ("python" + WAVE_DASH, "python"),
        ("python" + JOY, "python"),
        ("python" + HEART, "python"),
        ("python" + THUMBS_UP, "python"),
        ("python" + FAMILY, "python"),
        ("python" + NOTE + SPARKLES + STAR, "python"),
        ("python" + STOPWATCH, "python"),
        ("python" + PLAY, "python"),
        ("x" + LEFT_RIGHT, "x"),
        ("python" + chr(0xAE) + VS16, "python"),          # registered sign drawn as an emoji
        ("python" + HOURGLASS, "python"),
        ("python" + ALARM + JOY, "python"),
        ("python" + ENGLAND, "python"),
        ("python!!" + VS16, "python!!"),                  # the double bang, normalized
        ("x" + SHRUGGING_WOMAN, "x"),
        ("x" + RAISING_HAND_MAN + JOY, "x"),
        ("python" + WAVY_DASH, "python"),
        ("python" + WAVY_DASH + VS16, "python"),
        ("yyds" + WHITE_STAR + BLACK_STAR, "yyds"),
        # Punctuation after the run does not keep it: these read as the
        # same text without the decoration does.
        ("python" + SMILE + ",java", "python,java"),
        ("new~/york", "new/york"),
        ("python!~", "python!"),
        ("python~!", "python!"),
        ("(python~)", "(python)"),
        ("python~/java" + JOY, "python/java"),
        ("c++~", "c++"),
        # Not after a word, or right before a letter or digit: kept.
        ("~python", "~python"),
        ("~", "~"),
        ("~!", "~!"),
        ("!~", "!~"),
        ('"~"', '"~"'),
        ("python~java", "python~java"),
        ("3~5", "3~5"),
        ("~python~", "~python"),
        (JOY + "python" + JOY, JOY + "python"),
        ("python" + ENGLAND + "java", "python" + ENGLAND + "java"),
        (ENGLAND + "python", ENGLAND + "python"),
        ("python" + STOPWATCH + "java", "python" + STOPWATCH + "java"),
        # A selector right after a letter or digit: what it drew is letters
        # by now, or it draws a keycap.
        ("python" + VS16, "python" + VS16),
        ("pythoni" + VS16, "pythoni" + VS16),
        ("pythoni" + VS16 + "~", "pythoni" + VS16 + "~"),
        ("pythoni" + chr(0xFE0E), "pythoni" + chr(0xFE0E)),  # the text selector too
        ("yyds" + KEYCAP_ONE, "yyds" + KEYCAP_ONE),
        # Not decorations at all, drawn as emoji or not.
        ("python" + chr(0x23F1), "python" + chr(0x23F1)),  # stopwatch drawn as text
        ("x" + chr(0x2194), "x" + chr(0x2194)),
        ("c+" + VS16 + "+" + VS16, "c++"),
        ("c" + SHARP + VS16, "c" + SHARP),
        ("c" + HEAVY_TIMES + VS16, "c" + HEAVY_TIMES),
        ("nidoran" + MALE, "nidoran" + MALE),
        ("nidoran" + FEMALE + VS16, "nidoran" + FEMALE),
        ("x" + chr(0x200D) + "y" + FEMALE, "x" + chr(0x200D) + "y" + FEMALE),  # a sign the joiner does not reach
        ("3" + WAVY_DASH + "5", "3" + WAVY_DASH + "5"),
        ("python" + chr(0x2014) + VS16, "python" + chr(0x2014)),  # em dash is no symbol
        ("c" + SHARP, "c" + SHARP),
        ("b" + FLAT, "b" + FLAT),
        ("b" + NATURAL, "b" + NATURAL),
        ("c" + HEAVY_PLUS + HEAVY_PLUS, "c" + HEAVY_PLUS + HEAVY_PLUS),
        ("a" + HEAVY_MINUS, "a" + HEAVY_MINUS),
        ("a" + HEAVY_DIVIDE, "a" + HEAVY_DIVIDE),
        ("a" + HEAVY_TIMES, "a" + HEAVY_TIMES),
        ("python+", "python+"),
        ("python#", "python#"),
        ("python^_^", "python^_^"),
        ("python-", "python-"),
        ("python" + chr(0x2014), "python" + chr(0x2014)),   # em dash
        ("5" + chr(0xB0), "5" + chr(0xB0)),                 # degree sign
        ("python" + chr(0xAE), "python" + chr(0xAE)),       # registered sign
        ("x" + chr(0x2192), "x" + chr(0x2192)),             # arrow
        ("x" + chr(0x2776), "x" + chr(0x2776)),             # a dingbat digit is a digit
        ("x" + chr(0x2768) + chr(0x2769), "x" + chr(0x2768) + chr(0x2769)),  # dingbat brackets
        ("x" + chr(0x2B30), "x" + chr(0x2B30)),             # a math arrow among the emoji
    ],
)
def test_only_tildes_and_emoji_after_a_word_are_dropped(value, expected):
    assert knowledge_text.drop_trailing_decoration(value) == expected


# ── end to end: the passive turn context ────────────────────────────

async def test_turn_context_brings_the_card_for_a_word_ending_in_a_decoration(tmp_path):
    def card(title):
        return {
            "title": title,
            "terms": {"alias": [], "recognition": []},
            "tags": [],
            "summary": "",
            "content": "一张用来测试点名的卡片。",
        }

    pack = _pack("memes", entries=[card("yyds"), card("NET")])
    service = await _started(tmp_path)
    try:
        await _import(service, pack)
        await service.set_pack_auto_context("memes", True)
        for text in ("他真的是yyds", "他真的是yyds~", "yyds~", "I think he is yyds" + JOY, "yyds" + FULLWIDTH_TILDE):
            result = await service.turn_context(text=text)
            assert result["knowledge"]["card_ids"] == ["memes/yyds"], text
        for text in ("我用的是.net~", "learning .net~", "今天天气不错~"):
            assert (await service.turn_context(text=text))["result"] == "miss", text
    finally:
        await service.stop()
