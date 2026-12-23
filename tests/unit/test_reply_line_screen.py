# -*- coding: utf-8 -*-
"""A reply is ended where it starts writing the user's line, and only there.

History reaches the model as ``Name | text`` lines, and a model sometimes goes
on with that transcript by itself. The earlier rule cut at the second ``|`` of
a reply: tables, shell pipes and ``||`` never came out whole, while the first
made-up user line did. The first half pins ``ReplyLineScreen``; the second half
runs whole turns, with only the provider faked.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.core.context_append import ContextAppendMixin
from main_logic.omni_offline_client._reply_lines import (
    HISTORY_SYSTEM_LABELS, ReplyLineScreen,
)
from main_logic.tool_calling import ToolResult
from tests.unit.test_offline_turn_cancellation_e2e import (  # noqa: F401 - fixture
    _client, _emitted, _genai_available, _history_shape, _text, _tool_calls,
)

pytestmark = pytest.mark.unit

OWN, USER = "YUI", "小明"

TABLE = "列个表：\n\n| 菜 | 价格 |\n| --- | --- |\n| 面 | 12 |\n\n就这些。"
SHELL = "数行数：\n```bash\ncat a | grep b | wc -l\n```\n跑跑看。"
ORDINARY = {
    "table": TABLE,
    "shell_pipe_in_a_block": SHELL,
    "shell_pipe_inline": "用 `cat a | grep b | wc -l` 就行。",
    "shell_pipe_in_prose": "直接敲 cat a | grep b | wc -l 就行。",
    "or_operator": "```js\nif (a || b) {\n  run()\n}\n```\n好了。",
    "window_title": "标题是 CS336 | Spring 2026 | Lecture 6。",
    "name_opens_a_line": "嗯。\n小明你看，a | b | c 都行。\n小明",
    "name_before_or": "小明的代码是 x | y。\nYUI觉得 p | q 也行。",
    "label_inside_a_block": "记录长这样：\n```\n小明 | 你好\nYUI | 在呢\n```\n懂了吗？",
    "label_inside_a_tilde_block": "~~~text\n```\n小明 | 你好\n~~~\n懂了吗？",
    "row_of_an_unpiped_table": "名字 | 分数\n--- | ---\nYUI | 92\n小明 | 88\n\n你赢了。",
}


def _run(chunks, own=OWN, stop=(USER, *HISTORY_SYSTEM_LABELS)):
    screen = ReplyLineScreen(own, stop)
    shown = [screen.feed(chunk) for chunk in chunks]
    shown.append(screen.flush())
    assert all(not part or part.strip() for part in shown), "never a blank chunk"
    return "".join(shown), screen.triggered


def _splits(text):
    """The text whole, per character, and cut in two at every position."""
    yield [text]
    yield list(text)
    for cut in range(1, len(text)):
        yield [text[:cut], text[cut:]]


# ── ReplyLineScreen ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ORDINARY.values(), ids=ORDINARY)
def test_ordinary_pipes_pass_however_the_stream_is_split(text):
    for chunks in _splits(text):
        assert _run(chunks) == (text, False), chunks


@pytest.mark.parametrize("text, shown", [
    ("在呢。\n小明 | 我累了\nYUI | 歇会儿", "在呢。"),
    ("在呢。\n小明| 我累了", "在呢。"),
    ("在呢。\n小明|我累了", "在呢。"),
    ("在呢。\nSYSTEM_MESSAGE | 天气晴", "在呢。"),
    ("在呢。\nsystem | 提醒你喝水", "在呢。"),
    # Only her own label goes, at any line start.
    ("在呢。\nYUI | 怎么啦？\n小明 | 我累了", "在呢。\n怎么啦？"),
    ("YUI | 小明 | 我累了", ""),
    # A closed block and an ended table do not switch the check off.
    (SHELL + "\n小明 | 好", SHELL),
    (TABLE + "\n小明 | 好", TABLE),
    ("| a | b |\n| - | - |\n| 1 | 2 |\n小明 | 好", "| a | b |\n| - | - |\n| 1 | 2 |"),
    ("a | b\n- | -\n1 | 2\n\n小明 | 好", "a | b\n- | -\n1 | 2"),
    ("a | b\n- | -\n1 | 2\n# 结论\n小明 | 好", "a | b\n- | -\n1 | 2\n# 结论"),
    ("a | b\n- | -\n1 | 2\n就这些。\n小明 | 好", "a | b\n- | -\n1 | 2\n就这些。"),
    ("```只有一行```\n小明 | 好", "```只有一行```"),
])
def test_the_users_line_ends_the_reply_however_the_stream_is_split(text, shown):
    for chunks in _splits(text):
        out, triggered = _run(chunks)
        # How much of the line break before it was already out depends on the split.
        assert (out.rstrip(), triggered) == (shown, True), chunks


def test_the_label_of_appended_system_context_is_a_stop_label():
    """It reaches the next session as a ``label | text`` line too."""
    manager = SimpleNamespace(master_name=USER, lanlan_name=OWN)
    ContextAppendMixin._append_context_to_new_session_cache(manager, "system", "提醒")
    assert manager.next_session_context_messages[0]["role"] in HISTORY_SYSTEM_LABELS


def test_her_own_label_goes_and_the_text_stays():
    for chunks in _splits("在呢。\nYUI | 怎么啦？\nYUI|说嘛。\nYUI |"):
        out, triggered = _run(chunks)
        assert (out.rstrip(), triggered) == ("在呢。\n怎么啦？\n说嘛。", False), chunks


def test_only_an_undecided_line_start_is_held():
    screen = ReplyLineScreen(OWN, (USER,))
    assert screen.feed("好的。\n小") == "好的。\n"
    assert screen.feed("明") == ""
    assert screen.feed("，来") == "小明，来"
    assert screen.feed("小") == "小", "the middle of a line is never held"


def test_blank_chunks_join_the_text_that_follows():
    screen = ReplyLineScreen()
    assert [screen.feed(part) for part in ("\n", " ", "a", "\n", "  ", "b", "\n")] == [
        "", "", "a", "", "", "\n  b", "",
    ]
    assert screen.flush() == "", "a trailing blank is not sent"


def test_a_new_segment_starts_clean():
    screen = ReplyLineScreen(OWN, (USER,))
    screen.feed("```\n代码没收尾\n小")
    screen.reset()
    assert screen.feed("好\n小明 | 累") == "好\n"
    assert screen.triggered


# ── Whole turns ─────────────────────────────────────────────────────────────

def _named_client(prefix_size=6, **kwargs):
    client = _client(**kwargs)
    client.lanlan_name, client.master_name = OWN, USER
    client._prefix_buffer_size = prefix_size
    return client


async def _reply(chunks, **kwargs):
    client = _named_client(**kwargs)
    client.script = [[*map(_text, chunks), _text("", "stop")]]
    await client.stream_text("Q")
    shown = "".join(_emitted(client))
    assert _history_shape(client)[-1] == ("ai", shown, None), "history keeps what was shown"
    return shown


@pytest.mark.parametrize("prefix_size", [0, 6, 500], ids=["no_prefix", "stream", "end_of_stream"])
@pytest.mark.parametrize("split", ["whole", "lines", "characters"])
@pytest.mark.parametrize("text", [TABLE, SHELL, ORDINARY["or_operator"]], ids=["table", "shell", "or"])
async def test_tables_and_code_reach_the_user_whole(text, split, prefix_size):
    """``characters`` sends every line break as a chunk of its own. A prefix
    buffer longer than the reply takes the end-of-stream flush instead."""
    chunks = {"whole": [text], "lines": text.splitlines(keepends=True), "characters": list(text)}[split]
    assert await _reply(chunks, prefix_size=prefix_size) == text


@pytest.mark.parametrize("chunks, expected", [
    (["看代码：\n```py", "\n", "a = 1", "\n", "b = 2", "\n", "```", "\n", "好了"],
     "看代码：\n```py\na = 1\nb = 2\n```\n好了"),
    (["列个表：", "\n\n", "| a | b |", "\n", "| - | - |", "\n", "| 1 | 2 |"],
     "列个表：\n\n| a | b |\n| - | - |\n| 1 | 2 |"),
], ids=["code", "table"])
@pytest.mark.parametrize("entry", ["stream_text", "prompt_ephemeral"])
async def test_a_line_break_streamed_alone_is_kept(entry, chunks, expected):
    client = _named_client()
    client.script = [[*map(_text, ["\n", *chunks]), _text("", "stop")]]
    if entry == "stream_text":
        await client.stream_text("Q")
    else:
        assert await client.prompt_ephemeral("callback") is True
    emitted = _emitted(client)
    assert "".join(emitted) == expected
    assert all(part.strip() for part in emitted), "still no blank chunk for UI/TTS"


@pytest.mark.parametrize("prefix_size", [0, 6, 500])
@pytest.mark.parametrize("opening", ["", "YUI | "], ids=["bare", "own_label"])
async def test_the_users_line_is_neither_shown_nor_remembered(opening, prefix_size):
    text = opening + "在呢，怎么啦？\n小明 | 我有点累\nYUI | 那歇会儿\n小明 | 好"
    for chunks in ([text], text.splitlines(keepends=True), list(text)):
        assert (await _reply(chunks, prefix_size=prefix_size)).rstrip() == "在呢，怎么啦？"


@pytest.mark.parametrize("prefix_size", [0, 6, 500])
@pytest.mark.parametrize("opening", ["\n小明 | 我有点累\n", "YUI | 小明 | 我有点累\n", "system | 提醒\n"])
async def test_a_reply_that_opens_with_somebody_elses_line_is_rejected_as_one(opening, prefix_size):
    """A line break or her own label hides it from the name prefix check; the
    turn still goes the way of a reply opening with the user's name, not that
    of an empty answer."""
    client = _named_client(prefix_size=prefix_size)
    client.max_response_rerolls = 1
    client._notify_response_discarded = AsyncMock()
    client.script = [
        [_text(opening), _text("还有", "stop")],
        [_text("在呢，怎么啦？"), _text("", "stop")],
    ]
    await client.stream_text("Q")
    assert [call.args[:4] for call in client._notify_response_discarded.await_args_list] == [
        ("role_hallucination", 1, 2, True),
    ]
    assert len(client.requests) == 2
    assert _emitted(client) == ["在呢，怎么啦？"]


async def test_the_retry_after_a_tool_sends_its_result_along():
    """The tool already ran: the model gets its result, not a fresh turn."""
    ran = []

    async def handler(call):
        ran.append(call.call_id)
        return ToolResult(call_id=call.call_id, name=call.name, output={"found": "rain"})

    client = _named_client(handler=handler)
    client.max_response_rerolls = 1
    client._notify_response_discarded = AsyncMock()
    client.script = [
        [_tool_calls("c1")],
        [_text("\n小明 | 我有点累\n"), _text("", "stop")],
        [_text("查到了，会下雨。"), _text("", "stop")],
    ]
    await client.stream_text("Q")
    assert ran == ["c1"]
    assert len(client.requests) == 3
    assert "rain" in str(client.requests[2])
    assert _emitted(client) == ["查到了，会下雨。"]


async def test_a_tool_called_after_a_table_still_runs():
    ran = []

    async def handler(call):
        ran.append(call.call_id)
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})

    client = _named_client(handler=handler)
    table = "先看表：\n| a | b |\n| - | - |\n| 1 | 2 |\n"
    client.script = [
        # The round ends on a held line start: it is shown before the tool text.
        [_text(table), _text("小明"), _tool_calls("c1")],
        [_text("查到了，没问题。"), _text("", "stop")],
    ]
    await client.stream_text("Q")
    assert ran == ["c1"]
    assert "".join(_emitted(client)) == table + "小明查到了，没问题。"
    assert _history_shape(client)[1][1] == table + "小明"


@pytest.mark.parametrize("entry", ["stream_text", "prompt_ephemeral"])
async def test_the_text_after_a_tool_starts_a_segment_of_its_own(entry):
    """No trailing blank of the text before it, and no unclosed code block
    that would let the user's line through."""
    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})

    client = _named_client(prefix_size=0, handler=handler)
    before = "先看代码：\n```\na = 1"
    client.script = [
        [_text(before), _text("\n"), _tool_calls("c1")],
        [_text("查到了。"), _text("\n小明 | 好的"), _text("", "stop")],
    ]
    if entry == "stream_text":
        await client.stream_text("Q")
        assert "".join(_emitted(client)).rstrip() == before + "查到了。"
    else:
        assert await client.prompt_ephemeral("callback") is True
        assert _emitted(client)[:2] == [before, "查到了。"]


async def test_held_text_is_dropped_with_a_reply_the_length_guard_stopped():
    client = _named_client()
    client.enable_response_guard = True
    client.enable_long_response_summary = False
    client.max_response_length = 20
    client.max_response_rerolls = 0
    long_line = "今天天气很好，我们出去玩吧。" * 8
    client.script = [[_text("好呀。"), _text(long_line + "\n小明"), _text("", "stop")]]
    await client.stream_text("Q")
    assert "小明" not in "".join(_emitted(client))
