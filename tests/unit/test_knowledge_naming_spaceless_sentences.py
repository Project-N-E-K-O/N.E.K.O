"""Naming a card inside a sentence written without spaces.

Chinese and Japanese chat messages have no spaces, so to the naming rule a
whole sentence is one "word". A tilde, an emoji or a quote at either end of
that word used to leave all of it out, and the card title in the middle went
unseen. These tests pin the sentence shapes that must name the card, and the
protections the whole-word rule gave that must stay: ".net", "c++", "C#" and
"AT&T" are not the names left when the symbol is dropped, and sentences
written with spaces behave as before.
"""

from __future__ import annotations

import pytest

from services.knowledge.retrieval import named_in_text, names_in_query
from services.knowledge.store import StoredEntry
from tests.knowledge_fixtures import _import, _pack, _started

pytestmark = pytest.mark.unit


def _stored(title, *, alias=(), recognition=()):
    return StoredEntry(
        entry_id=1, pack_id="p", title=title,
        terms={"alias": list(alias), "recognition": list(recognition)},
        tags=[], summary="", content="", disabled=False,
    )


def _passive(text, title):
    """The passive rule with the shipped minimum name lengths."""
    return named_in_text(text, _stored(title), min_cjk_chars=2, min_latin_chars=3)


# ── sentences that already named the card ───────────────────────────

@pytest.mark.parametrize(
    "text",
    [
        "我直接评论了一句我好了",
        "我直接评论了一句我好了。",
        "我直接评论了一句我好了！",
        "我直接评论了一句我好了…",
        "我直接评论了一句「我好了」",
        "我直接评论了一句“我好了”吧",
        "我直接评论了一句我好了QAQ",
        "我直接评论了一句我好了www",
        "我好了",
        "“我好了”",
    ],
)
def test_plain_and_punctuated_sentences_still_name_the_card(text):
    assert _passive(text, "我好了") is True


# ── the reported shapes: a symbol at the edge of the sentence ───────

@pytest.mark.parametrize(
    "text",
    [
        "我直接评论了一句“我好了”",           # closing curly quote ends the sentence
        "“我好了”是什么梗",                   # opening curly quote starts it
        '我直接评论了一句"我好了"',            # straight quotes
        "我直接评论了一句我好了~",             # tilde
        "~我直接评论了一句我好了",
        "我直接评论了一句我好了～",            # full-width tilde
        "我直接评论了一句我好了~~~",
        "我直接评论了一句我好了〜",            # wave dash
        "我直接评论了一句我好了——",            # dashes
        "我直接评论了一句我好了😊",            # emoji
        "我直接评论了一句我好了😭😭😭",
        "我直接评论了一句我好了❤️",            # emoji with a variation selector
        "😊我直接评论了一句我好了",
        "我直接评论了一句我好了(≧▽≦)",        # kaomoji
        "我直接评论了一句我好了^_^",
        "我直接评论了一句我好了>_<",
        "我直接评论了一句我好了♪",
        "我直接评论了一句我好了☆",
    ],
)
def test_a_symbol_at_the_edge_of_a_sentence_does_not_hide_the_name(text):
    assert _passive(text, "我好了") is True


@pytest.mark.parametrize(
    "text",
    [
        "今天好开心😊我直接评论了一句我好了",   # emoji between clauses
        "我直接评论了一句我好了+1",
        "我直接评论了一句**我好了**",          # markdown emphasis
        "我在学c++，然后我直接评论了一句我好了",
        "我好了=。=就这样吧",
    ],
)
def test_a_symbol_inside_a_sentence_does_not_hide_the_name(text):
    assert _passive(text, "我好了") is True


def test_japanese_sentences_name_the_card_too():
    assert _passive("今日はマイクラやったよ〜", "マイクラ") is True
    assert _passive("今日はマイクラやったよ♪", "マイクラ") is True
    assert _passive("今日はマイクラやったよ", "マイクラ") is True


def test_a_phrase_still_cannot_span_a_symbol():
    # The title is one CJK run; two runs with an emoji between are not it.
    assert _passive("我好😊了", "我好了") is False
    assert _passive("我好~了", "我好了") is False
    # A left-out word leaves a gap, inside a sentence as between spaces.
    assert names_in_query("new c++ york", _stored("New York")) is False
    assert names_in_query("海底捞c++火锅~", _stored("海底捞 火锅")) is False
    assert names_in_query("海底捞😊x火锅~", _stored("海底捞 火锅")) is False
    assert names_in_query("海底捞at&t火锅~", _stored("海底捞 火锅")) is False
    assert names_in_query("海底捞，火锅~", _stored("海底捞 火锅")) is True
    # One glued word among several: the gap sits where that word was.
    assert names_in_query("海底捞python,java#火锅", _stored("Python 火锅")) is False
    assert names_in_query("海底捞python,java#火锅", _stored("海底捞 Python")) is True
    # A symbol inside the stretch leaves all of it out, as it does a word.
    assert names_in_query("海底捞java#,python火锅", _stored("海底捞 Python")) is False
    assert names_in_query("海底捞java#,python火锅", _stored("Python 火锅")) is False


def test_a_short_name_still_needs_the_whole_message():
    assert _passive("我家有只猫~", "猫") is False
    assert _passive("我家有只猫😊", "猫") is False


# ── names in other scripts inside such a sentence ───────────────────

@pytest.mark.parametrize(
    "text, title",
    [
        ("我今天玩了minecraft，好开心~", "Minecraft"),
        ("我今天玩了minecraft——超好玩~", "Minecraft"),
        ("~今天学了python", "Python"),
        # A symbol after the word's own closing punctuation is not glued to it.
        ("我想玩“minecraft”~", "Minecraft"),
        ("我在看《minecraft》~", "Minecraft"),
        ("他真的是yyds！😂", "yyds"),
        ("你平时那么嚣张，你个logo。~", "logo"),
        ("~《minecraft》真好玩", "Minecraft"),
        ("今天不错。python也学了~", "Python"),   # sentence punctuation is not part of the word
        ("今天不错，python也学了~", "Python"),
        ("我好了…python真好~", "Python"),       # an ellipsis is not the period of ".net"
        ("我好了...python真好~", "Python"),
        ("minecraft真好玩~", "Minecraft"),
        ("他说“我好了python”真好~", "Python"),
        ("“python”是什么", "Python"),
        ("我想玩“minecraft”", "Minecraft"),
        ("他说，“minecraft”", "Minecraft"),
        ("他说“python很好”~", "Python"),
        ("今天好开心😊，然后玩了minecraft", "Minecraft"),
        ("今天好开心😊，minecraft真好玩", "Minecraft"),  # the emoji does not touch the word
        ("我在学c++和python", "Python"),
        ("我在看re:zero呢~", "Re:Zero"),
    ],
)
def test_a_word_between_cjk_runs_is_named_when_no_symbol_touches_it(text, title):
    assert _passive(text, title) is True


def test_a_name_of_a_word_and_a_cjk_run_is_named_across_the_cut():
    # Too short for the passive rule either way; the query rule has no minimum.
    assert names_in_query("我在b站看的", _stored("B站")) is True
    assert names_in_query("我在b站看的~", _stored("B站")) is True
    assert names_in_query("我在b++站看的~", _stored("B站")) is False


@pytest.mark.parametrize(
    "text, title",
    [
        # A word glued to a symbol is still not the plain name, exactly as
        # between spaces ("I love python^_^" below). Tildes and emoji after
        # a word are the exception: test_knowledge_naming_trailing_decoration.
        ("我最近在学python^_^", "Python"),
        ("今天好开心😊minecraft真好玩", "Minecraft"),
        ("他真的是yyds+1", "yyds"),
        ("这波操作666%", "666"),
        # A lone period before a word is taken as the word's own (".net"), so
        # a sentence cut with a half-width period loses the word after it.
        ("今天不错.python也学了~", "Python"),
    ],
)
def test_a_word_glued_to_a_symbol_is_left_out_inside_a_sentence_too(text, title):
    assert _passive(text, title) is False


# ── protections: a name with a symbol is not the name without it ────

@pytest.mark.parametrize(
    "text, title",
    [
        ("我在学c++呢~", "C"),
        ("我在学c++", "C"),
        ("c++真难~", "C"),
        ("我用c#写的~", "C"),
        ("我在学c++17~", "17"),
        ("c++语言真难~", "C语言"),
        (".net真好用~", "NET"),
        ("我用.net开发~", "NET"),             # the period belongs to the word after CJK text too
        ("~今天学了.net", "NET"),
        ("我用“.net”开发~", "NET"),
        ("我用的是，.net~", "NET"),
        ("at&t的信号真差~", "AT"),
        ("at&t的信号真差~", "T"),
        ("信号最差的是at&t", "AT"),
        ("我的邮箱是john@gmail.com~", "Gmail"),
        ("我的邮箱是john@gmail.com~", "com"),
        ("$x是什么~", "X"),
        ("~他是lil'", "Lil"),
        ("'tis是什么意思~", "Tis"),
        ("我好了~c++", "C"),
        ("我在学c++。~", "C"),
        ("他是lil'。~", "Lil"),
        ("我用的是.net。~", "NET"),
        ("我在用“.net”~", "NET"),
    ],
)
def test_symbol_names_are_not_the_plain_names_inside_a_sentence(text, title):
    assert names_in_query(text, _stored(title)) is False


@pytest.mark.parametrize(
    "text, title",
    [
        ("Tell me about C++", "C++"),
        ("is C# hard?", "C#"),
        ("is AT&T a carrier?", "AT&T"),
        ("learning .NET today", ".NET"),
        ("我在学 C++ 呢~", "C++"),
        ("信号最差的是 AT&T ~", "AT&T"),
    ],
)
def test_symbol_names_are_still_named_as_written(text, title):
    assert names_in_query(text, _stored(title)) is True


# ── sentences written with spaces: nothing changes ──────────────────

@pytest.mark.parametrize(
    "text, title, expected",
    [
        ("Tell me about Python", "Python", True),
        ("프라이버시 설정", "프라이버시", True),
        ("오늘 프라이버시++", "프라이버시", False),
        ('What is "Python"?', "Python", True),
        ("What is “Python”?", "Python", True),
        ("is `Python` slow?", "Python", True),
        ("I love python today", "Python", True),
        ("I love python^_^", "Python", False),
        ("python+ is fun", "Python", False),
        ("😊python is fun", "Python", False),
        ("I love python 😊", "Python", True),
        ("learning .net today", "NET", False),
        (".net core", "Core", True),
        ("c++ tutorial", "C", False),
        ("c++ tutorial", "Tutorial", True),
        ("c++tutorial", "C", False),
        ("c++tutorial", "Tutorial", False),
        ("C#developer", "C", False),
        ("is AT&T a carrier?", "AT", False),
        ("is AT&T a carrier?", "T", False),
        ("is AT&T a carrier?", "Carrier", True),
        ("AT T", "AT&T", False),
        ("at&t-style plans", "Style", False),
        ("mail john@gmail.com now", "Gmail", False),
        ("mail john@gmail.com now", "com", False),
        ("who is Lil'?", "Lil", False),
        ("'tis the season", "Tis", False),
        ("$5 a month", "5", False),
        ("re:zero season 2", "Re:Zero", True),
        ("x-ray machines", "X-ray", True),
        ("use node.js daily", "Node.js", True),
        ("trip to new york", "New York", True),
        ("York and New Jersey", "New York", False),
        ("new c++ york", "New York", False),
        ("new 😊 york", "New York", True),
    ],
)
def test_sentences_with_spaces_behave_as_before(text, title, expected):
    assert names_in_query(text, _stored(title)) is expected


@pytest.mark.parametrize(
    "text, title, expected",
    [
        ("我在玩原神", "原神", True),
        ("我在玩 原神 呢~", "原神", True),
        ("我家有只猫", "猫", False),
        ("猫！", "猫", True),
        ("ai is cool", "AI", False),
        ("AI", "AI", True),
        ("learning javascript", "Java", False),
        ("c++ tips", "C", False),
        ("我在学javascript~", "Java", False),
        ("我在学javascript，好难~", "Java", False),
    ],
)
def test_passive_naming_rules_behave_as_before(text, title, expected):
    assert _passive(text, title) is expected


# ── end to end: the passive turn context ────────────────────────────

async def test_turn_context_brings_the_card_for_a_sentence_ending_in_a_tilde(tmp_path):
    pack = _pack("memes", entries=[
        {
            "title": "我好了",
            "terms": {"alias": [], "recognition": []},
            "tags": [],
            "summary": "",
            "content": "表示自己已经准备好了的一句网络用语。",
        },
    ])
    service = await _started(tmp_path)
    try:
        await _import(service, pack)
        await service.set_pack_auto_context("memes", True)
        for text in (
            "我直接评论了一句我好了",
            "我直接评论了一句我好了~",
            "我直接评论了一句“我好了”",
            "我直接评论了一句我好了😊",
        ):
            result = await service.turn_context(text=text)
            assert result["knowledge"]["card_ids"] == ["memes/我好了"], text
        assert (await service.turn_context(text="今天天气不错~"))["result"] == "miss"
    finally:
        await service.stop()
