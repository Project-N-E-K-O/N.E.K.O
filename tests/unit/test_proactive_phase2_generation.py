"""Focused compatibility tests for proactive Phase 2 streaming generation."""

from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, generation


class _FakeState:
    def __init__(self, *, preempted: bool = False) -> None:
        self.preempted = preempted

    def is_proactive_preempted(self, _speech_id: str | None = None) -> bool:
        return self.preempted


class _FakeManager:
    def __init__(self, *, preempted: bool = False) -> None:
        self.state = _FakeState(preempted=preempted)
        self.current_speech_id = "proactive-sid"
        self.handle_new_message = AsyncMock()
        self.last_user_activity_time = None
        self.last_user_engagement_time = None
        self.proactive_engagement_observation_started_at = 100.0


class _FakeStreamingLLM:
    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks

    async def __aenter__(self) -> "_FakeStreamingLLM":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        return None

    async def astream(self, _messages: list[object]):
        for content in self._chunks:
            yield SimpleNamespace(content=content)


def _make_llm_factory(chunks: list[str]):
    async def _make_llm(**_kwargs: object) -> _FakeStreamingLLM:
        return _FakeStreamingLLM(chunks)

    return _make_llm


def _patch_runtime_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the unit boundary independent from tokenizers/provider config."""
    monkeypatch.setattr(
        generation,
        "count_tokens",
        lambda text: len(text),
        raising=False,
    )
    monkeypatch.setattr(
        generation,
        "set_call_type",
        lambda _call_type: None,
        raising=False,
    )
    monkeypatch.setattr(
        generation,
        "leaks_thinking_in_content",
        lambda _model: False,
        raising=False,
    )


async def _generate(
    mgr: _FakeManager,
    chunks: list[str],
    *,
    expects_source_tag: bool = True,
) -> generation.Phase2Generation:
    return await generation._generate_phase2_stream(
        mgr=mgr,
        proactive_sid="proactive-sid",
        character_name="兰兰",
        messages=[object(), object()],
        make_llm=_make_llm_factory(chunks),
        phase2_use_vision=False,
        phase2_disable_thinking=True,
        conversation_model="fake-model",
        expects_source_tag=expects_source_tag,
        proactive_lang="zh",
        master_name="博士",
        human_text="开始生成",
        screenshot_b64=None,
    )


@pytest.mark.asyncio
async def test_chat_tag_returns_clean_generated_text(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(mgr, ["[CHAT]\n", "博士，今天也辛苦啦。"])

    assert generated == generation.Phase2Generation(
        result=None,
        full_text="博士，今天也辛苦啦。",
        response_text="博士，今天也辛苦啦。",
        source_tag="CHAT",
    )
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_label_only_chunk_defers_to_following_legal_tag(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(
        mgr,
        ["当前屏幕观察\n", "[WEB]\n", "看这个链接"],
    )

    assert generated == generation.Phase2Generation(
        result=None,
        full_text="看这个链接",
        response_text="看这个链接",
        source_tag="WEB",
    )
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_screen_only_chunk_defers_to_following_legal_tag(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(
        mgr,
        ["[Screen]\n", "[WEB]\n", "看这个链接"],
    )

    assert generated == generation.Phase2Generation(
        result=None,
        full_text="看这个链接",
        response_text="看这个链接",
        source_tag="WEB",
    )
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "body", "source"),
    [
        ("[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("[Screen]\n[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("当前屏幕观察\n[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("\ufeff[Screen]\u200b[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("chat/[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("/chat /api", "/api", "CHAT"),
        ("chat/hello", "chat/hello", ""),
        ("当前屏幕观察到你正在写代码", "当前屏幕观察到你正在写代码", ""),
        ("[Screen]\n[W", "[W", "CHAT"),
        ("[Screen]\n[docs]", "[docs]", "CHAT"),
        ("主动搭话\n[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("我想主动搭话\n你好", "我想主动搭话\n你好", ""),
        ("[CHAT]\n我想主动搭话\n你好", "我想主动搭话\n你好", "CHAT"),
        ("[Screen]\n我想主动搭话\n你好", "我想主动搭话\n你好", "CHAT"),
        ("\ufeff主动搭话\n[CHAT]\n你好", "你好", "CHAT"),
        ("\u200b \ufeff主动搭话\n[WEB]\n你好", "你好", "WEB"),
        ("\ufeff我想主动搭话\n你好", "\ufeff我想主动搭话\n你好", ""),
        ("chat /[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("/screen /[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("QQ ／\ufeff[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("chat /[docs]\n正文", "/[docs]\n正文", "CHAT"),
        ("QQ\n/api", "/api", "CHAT"),
        ("Older memory cue\n/help", "/help", "CHAT"),
        ("QQ\r\n[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("QQ\n你好", "你好", "CHAT"),
        ("QQ聊天\n/api", "QQ聊天\n/api", ""),
    ],
)
async def test_prefix_result_is_independent_of_chunk_boundaries(
    monkeypatch, raw, body, source,
) -> None:
    _patch_runtime_guards(monkeypatch)
    expected = generation.Phase2Generation(
        result=None, full_text=body, response_text=body, source_tag=source,
    )
    # Every two-chunk split plus single-character chunks includes cuts inside
    # labels, punctuation and whitespace, not just handpicked whole-tag chunks.
    partitions = [[raw], list(raw)] + [
        [raw[:cut], raw[cut:]] for cut in range(1, len(raw))
    ]
    for chunks in partitions:
        mgr = _FakeManager()
        generated = await _generate(mgr, chunks, expects_source_tag=bool(source))
        assert generated == expected, chunks
        mgr.handle_new_message.assert_not_awaited()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("我想主动搭话\n你好", ("我想主动搭话\n你好", "")),
        ("[CHAT]\n我想主动搭话\n你好", ("我想主动搭话\n你好", "CHAT")),
        ("  主动搭话\n[WEB]\n你好", ("你好", "WEB")),
        ("主动搭话\n我想主动搭话\n你好", ("我想主动搭话\n你好", "")),
    ],
)
def test_final_prefix_parser_only_removes_leading_heading(raw, expected) -> None:
    assert generation._parse_proactive_phase2_prefix(raw, final=True) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prefix", "source"),
    [
        ("[屏幕/插件]，", "CHAT"),
        ("[Screen / Plugin]：", "CHAT"),
        ("\ufeff[螢幕／外掛]、", "CHAT"),
        ("[插件]；", "CHAT"),
        ("[网络/插件]，", "WEB"),
        ("[Plugin / WEB]，", "WEB"),
        ("[窗口标题]：", "CHAT"),
        ("插件：，", "CHAT"),
        ("網路：、", "WEB"),
        ("屏幕：\n", "CHAT"),
        ("[屏幕/插件]，[MUSIC]，", "MUSIC"),
        ("[CHAT]\n[屏幕/插件]，", "CHAT"),
        ("（Screen/Plugin）", "CHAT"),
        ("(屏幕／插件)，", "CHAT"),
    ],
)
@pytest.mark.parametrize(
    "body",
    [
        "要不要先试试把字幕字号调大一点？",
        "你刚才说的[下一步]，现在要做吗？",
        "试试 /help，或者先休息一会儿。",
    ],
)
async def test_phase2_recovers_imitated_source_framing(monkeypatch, prefix, source, body):
    _patch_runtime_guards(monkeypatch)
    raw = prefix + body
    expected = generation.Phase2Generation(
        result=None, full_text=body, response_text=body, source_tag=source,
    )
    for chunks in ([raw], list(raw)):
        generated = await _generate(_FakeManager(), chunks, expects_source_tag=True)
        assert generated == expected


def test_phase2_replays_model_parenthesized_source_label():
    body = "是模组加载报错还是运行的时候出问题呀？"
    assert generation._parse_proactive_phase2_prefix(
        "（Screen/Plugin）" + body, final=True,
    ) == (body, "CHAT")
    for text in ("（屏幕）有点亮", "（屏幕感知到你在对比不同镜头）这两个差别大吗？"):
        assert generation._parse_proactive_phase2_prefix(text, final=True) == (text, "")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("来源：屏幕／插件\n要休息吗？\n[插件]：也可以先喝水。", "要休息吗？\n也可以先喝水。"),
        ("（屏幕感知到进度条在移动）\n要休息吗？", "要休息吗？"),
        ("[屏幕观察：用户正在剪辑视频] 要休息吗？", "要休息吗？"),
        ("，[屏幕][插件][网络]，要休息吗？", "要休息吗？"),
        ("【屏幕/插件】要休息吗？\n［屏幕／插件］喝点水吧。", "要休息吗？\n喝点水吧。"),
        ('{"source":"屏幕/插件","text":"要休息吗？"}', "要休息吗？"),
        ('```json\n{"source":"屏幕/插件","text":"要休息吗？"}\n```', "要休息吗？"),
        ("source: screen/plugin\ntext: 要休息吗？", "要休息吗？"),
        ("[1分钟前·屏幕/插件] 要休息吗？", "要休息吗？"),
        ("（我猜）是调试卡住了吧？", "（我猜）是调试卡住了吧？"),
        ("（看到你回来真开心）今天过得怎么样？", "（看到你回来真开心）今天过得怎么样？"),
        ("（看到你在整理照片）要帮忙分类吗？", "要帮忙分类吗？"),
        (
            "这篇讲得挺清楚：\n[屏幕/设置](https://example.org) 里能改。",
            "这篇讲得挺清楚：\n[屏幕/设置](https://example.org) 里能改。",
        ),
        (
            "参考这里：\n[屏幕/插件](https://example.org) 里能改。",
            "参考这里：\n[屏幕/插件](https://example.org) 里能改。",
        ),
        ("参考这里：\n[屏幕/插件]里能改。", "参考这里：\n里能改。"),
        (
            "[屏幕/插件](https://example.org) 里能改。",
            "[屏幕/插件](https://example.org) 里能改。",
        ),
        ("[屏幕/插件]里能改。", "里能改。"),
        ("[屏幕](笑)你又在熬夜了", "(笑)你又在熬夜了"),
        ("[Screen](lol) still up?", "(lol) still up?"),
        ("[屏幕/设置](www.example.org) 里能改。", "[屏幕/设置](www.example.org) 里能改。"),
        ("[屏幕/插件](/settings) 里能改。", "[屏幕/插件](/settings) 里能改。"),
        (
            "[屏幕/插件](https://en.wikipedia.org/wiki/Plug-in_(computing)) 看看这个。",
            "[屏幕/插件](https://en.wikipedia.org/wiki/Plug-in_(computing)) 看看这个。",
        ),
        ("给你推荐一首歌：", "给你推荐一首歌："),
        ("Guess what:", "Guess what:"),
        ("（屏幕）看起来有点亮。\n插件安装好了。", "（屏幕）看起来有点亮。\n插件安装好了。"),
        ('{"source":"插件"}', ""),
        ('{"text":', ""),
        ("source: screen/plugin", ""),
        ("要不我们先，", ""),
        ("先说一句。\n[屏幕/插件", ""),
    ],
)
def test_phase2_cleans_and_validates_every_reply_line(raw, expected):
    assert generation._clean_proactive_reply(raw) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_text", ["[CHAT]再试一次吧。", '[CHAT]{"source":"插件"}'])
async def test_phase2_retries_invalid_envelope_once(monkeypatch, retry_text):
    _patch_runtime_guards(monkeypatch)
    retry = AsyncMock(return_value=SimpleNamespace(content=retry_text))
    monkeypatch.setattr(_FakeStreamingLLM, "ainvoke", retry, raising=False)
    mgr = _FakeManager()
    generated = await _generate(mgr, list('[CHAT]{"source":"插件"}'))
    retry.assert_awaited_once()
    if retry_text.endswith("。"):
        mgr.handle_new_message.assert_not_awaited()
        assert generated.response_text == "再试一次吧。"
    else:
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
        assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
        assert not generated.response_text


@pytest.mark.asyncio
async def test_phase2_retries_provider_truncation_even_without_terminal_punctuation(monkeypatch):
    _patch_runtime_guards(monkeypatch)

    async def truncated_stream(_self, _messages):
        yield SimpleNamespace(content="[CHAT]想问一下你现在")
        yield SimpleNamespace(content="", finish_reason="length")

    retry = AsyncMock(return_value=SimpleNamespace(content="[CHAT]你现在有空吗？"))
    monkeypatch.setattr(_FakeStreamingLLM, "astream", truncated_stream)
    monkeypatch.setattr(_FakeStreamingLLM, "ainvoke", retry, raising=False)
    generated = await _generate(_FakeManager(), [])
    retry.assert_awaited_once()
    assert generated.response_text == "你现在有空吗？"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        '[CHAT]{"text":"PASS"}',
        '[CHAT]{"text":"[PASS]"}',
        '[CHAT]{"text":"先休息\\u005bPASS\\u005d再聊。"}',
    ],
)
async def test_phase2_pass_revealed_by_unwrapping_is_not_delivered(monkeypatch, raw):
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()
    generated = await _generate(mgr, [raw])
    assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
    assert not generated.response_text


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["[CHAT]", ""])
@pytest.mark.parametrize(
    "body",
    [
        "[屏幕/插件](https://example.org) 里能改。",
        "[屏幕/插件](https://en.wikipedia.org/wiki/Plug-in_(computing)) 看看这个。",
    ],
)
async def test_phase2_keeps_first_line_markdown_link(monkeypatch, tag, body):
    _patch_runtime_guards(monkeypatch)
    raw = tag + body
    for chunks in ([raw], list(raw)):
        generated = await _generate(
            _FakeManager(), chunks, expects_source_tag=raw.startswith("[CHAT]"),
        )
        assert generated.response_text == body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    ["[屏幕](笑)你又在熬夜了", "[CHAT][屏幕](笑)你又在熬夜了"],
)
async def test_phase2_non_url_parenthetical_does_not_shield_leaked_label(monkeypatch, raw):
    _patch_runtime_guards(monkeypatch)
    for chunks in ([raw], list(raw)):
        generated = await _generate(_FakeManager(), chunks, expects_source_tag=False)
        assert generated.response_text == "(笑)你又在熬夜了"


@pytest.mark.asyncio
async def test_phase2_pipe_fence_applies_after_envelope_decoding(monkeypatch):
    _patch_runtime_guards(monkeypatch)
    generated = await _generate(_FakeManager(), ['[CHAT]{"text":"a\\uff5cb\\uff5cc"}'])
    assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
    assert not generated.response_text


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "reason"), [
    ("[CHAT]tool_code\nprint(recall_memory(query='照片'))\n照片呢？", contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY),
    ('[CHAT]{"text":"Recall\\u005fMemory(query=1)"}', contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY),
    # the model's own opt-out stays an opt-out
    ('[CHAT]{"text":"\\u005bPASS] recall_memory"}', contracts.PROACTIVE_REASON_PASS_MODEL_PASS),
])
async def test_phase2_drops_a_tool_call_written_as_text_without_a_rewrite(monkeypatch, reply, reason):
    _patch_runtime_guards(monkeypatch)
    retry = AsyncMock()
    monkeypatch.setattr(_FakeStreamingLLM, "ainvoke", retry, raising=False)
    generated = await _generate(_FakeManager(), [reply])
    retry.assert_not_awaited()
    assert generated.result.body["reason_code"] == reason
    assert not generated.response_text


@pytest.mark.asyncio
async def test_phase2_format_fix_result_still_passes_pipe_fence(monkeypatch):
    _patch_runtime_guards(monkeypatch)

    async def truncated_stream(_self, _messages):
        yield SimpleNamespace(content="[CHAT]想问一下你现在")
        yield SimpleNamespace(content="", finish_reason="length")

    retry = AsyncMock(return_value=SimpleNamespace(content="[CHAT]先喝水|再休息|慢慢来。"))
    monkeypatch.setattr(_FakeStreamingLLM, "astream", truncated_stream)
    monkeypatch.setattr(_FakeStreamingLLM, "ainvoke", retry, raising=False)
    generated = await _generate(_FakeManager(), [])
    retry.assert_awaited_once()
    assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
    assert not generated.response_text


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["[Screen]\n[PASS]", "当前屏幕观察\n[PASS]", "[CHAT]\n[PASS]"])
async def test_pass_after_prefix_is_blocked_at_every_split(monkeypatch, raw) -> None:
    _patch_runtime_guards(monkeypatch)
    for cut in range(1, len(raw)):
        mgr = _FakeManager()
        generated = await _generate(mgr, [raw[:cut], raw[cut:]])
        assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks",
    [
        ["[Screen]\n", "a|", "b｜"],
        ["[Screen]\n", "x" * 451],
        ["[Screen]\n", "x" * 301],
    ],
)
async def test_pending_prefix_still_enforces_stream_limits(monkeypatch, chunks) -> None:
    _patch_runtime_guards(monkeypatch)
    generated = await _generate(_FakeManager(), chunks)
    assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY


@pytest.mark.asyncio
async def test_user_preemption_while_prefix_is_pending(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    async def preempted_stream(self, messages):
        yield SimpleNamespace(content="[Screen]\n[W")
        mgr.state.preempted = True
        yield SimpleNamespace(content="EB]\n看这个链接")

    monkeypatch.setattr(_FakeStreamingLLM, "astream", preempted_stream)
    generated = await _generate(mgr, [])
    assert generated.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_label_only_output_becomes_generation_empty(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(mgr, ["[CHAT]\n", "QQ/"])

    assert generated.result is not None
    assert (
        generated.result.body["reason_code"]
        == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
    )
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)


@pytest.mark.asyncio
async def test_bare_pass_returns_model_pass_and_clears_proactive_tts(
    monkeypatch,
) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(mgr, ["PASS"])

    assert generated.result is not None
    assert generated.result.body["action"] == "pass"
    assert (
        generated.result.body["reason_code"]
        == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
    )
    assert generated.full_text == ""
    assert generated.response_text == ""
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)


@pytest.mark.asyncio
async def test_pass_sentinel_split_across_chunks_is_still_blocked(
    monkeypatch,
) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(mgr, ["[CHAT]\n", "不能说 [PA", "SS]"])

    assert generated.result is not None
    assert (
        generated.result.body["reason_code"]
        == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
    )
    mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)


@pytest.mark.asyncio
async def test_tagless_text_remains_valid_when_tag_contract_is_disabled(
    monkeypatch,
) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager()

    generated = await _generate(
        mgr,
        ["纯文本模式也可以正常搭话。"],
        expects_source_tag=False,
    )

    assert generated.result is None
    assert generated.full_text == "纯文本模式也可以正常搭话。"
    assert generated.response_text == "纯文本模式也可以正常搭话。"
    assert generated.source_tag == ""
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_preemption_does_not_clear_user_reply_tts(monkeypatch) -> None:
    _patch_runtime_guards(monkeypatch)
    mgr = _FakeManager(preempted=True)

    generated = await _generate(mgr, ["[CHAT]\n", "这句不应继续投递。"])

    assert generated.result is not None
    assert generated.result.body["action"] == "pass"
    assert (
        generated.result.body["reason_code"]
        == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    )
    mgr.handle_new_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replacement_sid", "expects_cleanup"),
    ((None, True), ("avatar-sid", False)),
)
async def test_initial_phase2_generation_aborts_after_ui_engagement(
    monkeypatch,
    replacement_sid,
    expects_cleanup,
) -> None:
    mgr = _FakeManager()

    async def generate_after_engagement(**_kwargs):
        mgr.last_user_engagement_time = 200.0
        if replacement_sid is not None:
            mgr.current_speech_id = replacement_sid
        return generation.Phase2Generation(
            result=None,
            full_text="这句不应继续投递。",
            response_text="这句不应继续投递。",
            source_tag="CHAT",
        )

    guard_output = AsyncMock()
    monkeypatch.setattr(generation, "_generate_phase2_stream", generate_after_engagement)
    monkeypatch.setattr(generation, "_guard_phase2_output", guard_output)
    monkeypatch.setattr(generation, "_loc", lambda *_args: "begin")

    output = await generation._run_phase2_generation(
        mgr=mgr,
        proactive_sid="proactive-sid",
        model_config=generation.ProactiveModelConfig(
            conversation_model="fake-model",
            conversation_base_url=None,
            conversation_api_key="fake-key",
            conversation_provider_type=None,
        ),
        character_name="兰兰",
        proactive_lang="zh",
        master_name="博士",
        system_prompt="system",
        dynamic_context="",
        screenshot_b64=None,
        focus_thinking=False,
        expects_source_tag=True,
        active_channels=[],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
    )

    guard_output.assert_not_awaited()
    if expects_cleanup:
        mgr.handle_new_message.assert_awaited_once_with(still_owned=ANY)
    else:
        mgr.handle_new_message.assert_not_awaited()
    assert output.result is not None
    assert (
        output.result.body["reason_code"]
        == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('use_vision', 'settings', 'expected_error'),
    [
        (True, {'proactiveVisionEnabled': True}, None),
        (True, {}, None),
        (True, {'proactiveVisionEnabled': False}, PermissionError),
        (True, OSError('synthetic preference failure'), OSError),
        (False, {'proactiveVisionEnabled': False}, None),
        (False, OSError('synthetic preference failure'), None),
    ],
)
async def test_model_factory_rechecks_vision_consent_without_blocking_text(
    monkeypatch, use_vision, settings, expected_error,
):
    from utils import preferences

    read = AsyncMock()
    if isinstance(settings, Exception):
        read.side_effect = settings
    else:
        read.return_value = settings
    create = AsyncMock(return_value=object())
    monkeypatch.setattr(preferences, 'aload_global_conversation_settings', read)
    monkeypatch.setattr(generation, 'create_chat_llm_async', create)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
        vision_model='vision-test', vision_api_key='synthetic',
    )
    if expected_error is not None:
        with pytest.raises(expected_error):
            await generation._make_proactive_llm(config, use_vision=use_vision)
        create.assert_not_awaited()
    else:
        await generation._make_proactive_llm(config, use_vision=use_vision)
        assert create.await_args.args[0] == ('vision-test' if use_vision else 'text-test')
    if use_vision:
        assert read.await_count == (1 if expected_error else 2)
        assert all(call.kwargs == {"strict": True} for call in read.await_args_list)
    else:
        read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['revoke', 'read_error', 'cancel', 'close_error', 'allowed', 'text'])
async def test_client_creation_wait_rechecks_consent_and_closes_declined_client(monkeypatch, change):
    import asyncio
    from utils import preferences

    started = asyncio.Event()
    release = asyncio.Event()
    llm = SimpleNamespace(aclose=AsyncMock())
    if change == 'close_error':
        llm.aclose.side_effect = OSError('synthetic close failure')
    allowed = True

    async def read(*, strict):
        assert strict is True
        if not allowed and change == 'read_error':
            raise OSError('synthetic preference failure after creation')
        if not allowed and change == 'cancel':
            raise asyncio.CancelledError()
        return {'proactiveVisionEnabled': allowed}

    async def create(*_args, **_kwargs):
        started.set()
        await release.wait()
        return llm

    read_mock = AsyncMock(side_effect=read)
    monkeypatch.setattr(preferences, 'aload_global_conversation_settings', read_mock)
    monkeypatch.setattr(generation, 'create_chat_llm_async', create)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
        vision_model='vision-test', vision_api_key='synthetic',
    )
    task = asyncio.create_task(generation._make_proactive_llm(config, use_vision=change != 'text'))
    await asyncio.wait_for(started.wait(), 1)
    allowed = change == 'allowed'
    release.set()
    if change in ('allowed', 'text'):
        assert await task is llm
        llm.aclose.assert_not_awaited()
    else:
        error = (OSError if change == 'read_error' else
                 asyncio.CancelledError if change == 'cancel' else PermissionError)
        with pytest.raises(error):
            await task
        llm.aclose.assert_awaited_once_with()
    if change == 'text':
        read_mock.assert_not_awaited()
    else:
        assert read_mock.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('when', ['creation', 'read', 'reenable'])
@pytest.mark.parametrize('use_vision', [True, False])
async def test_live_revocation_is_sticky_for_vision_but_does_not_block_text(monkeypatch, when, use_vision):
    import asyncio
    from utils import preferences

    manager = SimpleNamespace(enabled=True, epoch=0)
    started, release = asyncio.Event(), asyncio.Event()
    llm = SimpleNamespace(aclose=AsyncMock())
    reads = 0

    def revoke():
        manager.enabled = when == 'reenable'
        manager.epoch += 1

    def live_consent_check():
        return manager.enabled and manager.epoch == 0

    async def read(*, strict):
        nonlocal reads
        assert strict is True
        reads += 1
        if when == 'read' and reads == 2:
            revoke()
        # The settings POST has not persisted yet.
        return {'proactiveVisionEnabled': True}

    async def create(*_args, **_kwargs):
        started.set()
        await release.wait()
        return llm

    monkeypatch.setattr(preferences, 'aload_global_conversation_settings', read)
    monkeypatch.setattr(generation, 'create_chat_llm_async', create)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
        vision_model='vision-test', vision_api_key='synthetic',
    )
    task = asyncio.create_task(generation._make_proactive_llm(
        config, use_vision=use_vision, live_consent_check=live_consent_check,
    ))
    await asyncio.wait_for(started.wait(), 1)
    if when != 'read':
        revoke()
    release.set()
    if use_vision:
        with pytest.raises(PermissionError):
            await task
        llm.aclose.assert_awaited_once_with()
    else:
        assert await task is llm
        assert reads == 0
        llm.aclose.assert_not_awaited()
@pytest.mark.asyncio
@pytest.mark.parametrize('use_vision,when', [
    (True, 'before'), (False, 'before'), (True, 'read'),
    (True, 'creation'), (False, 'creation'),
])
async def test_retired_round_cannot_send_vision_or_text_after_model_creation(monkeypatch, use_vision, when):
    from utils import preferences

    current = when != 'before'
    client = SimpleNamespace(aclose=AsyncMock())

    async def read(**_kwargs):
        nonlocal current
        if when == 'read':
            current = False
        return {'proactiveVisionEnabled': True}

    async def create(*_args, **_kwargs):
        nonlocal current
        current = False
        return client

    factory = AsyncMock(side_effect=create)
    monkeypatch.setattr(preferences, 'aload_global_conversation_settings', AsyncMock(side_effect=read))
    monkeypatch.setattr(generation, 'create_chat_llm_async', factory)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
        vision_model='vision-test', vision_api_key='synthetic',
    )
    with pytest.raises(PermissionError):
        await generation._make_proactive_llm(
            config, use_vision=use_vision, round_is_current=lambda: current,
        )
    assert factory.await_count == int(when == 'creation')
    assert client.aclose.await_count == int(when == 'creation')


def test_retired_stream_cleanup_does_not_target_replacement_before_it_has_a_speech_id():
    from main_logic.session_state import SessionStateMachine
    from main_logic.proactive_chat.state import _proactive_turn_still_owned

    manager = SimpleNamespace(current_speech_id='old-speech', state=SessionStateMachine('test'))
    assert not _proactive_turn_still_owned(manager, 'old-speech')


@pytest.mark.asyncio
@pytest.mark.parametrize('consent', ['granted', 'live-revoked', 'persisted-off'])
async def test_text_call_carrying_screen_material_requires_vision_consent(monkeypatch, consent):
    """Window-derived text sent to a text model needs the same consent as an image."""
    from utils import preferences

    read = AsyncMock(return_value={'proactiveVisionEnabled': consent != 'persisted-off'})
    create = AsyncMock(return_value=SimpleNamespace(aclose=AsyncMock()))
    monkeypatch.setattr(preferences, 'aload_global_conversation_settings', read)
    monkeypatch.setattr(generation, 'create_chat_llm_async', create)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
        vision_model='vision-test', vision_api_key='synthetic',
    )
    live = lambda: consent != 'live-revoked'  # noqa: E731

    if consent == 'granted':
        await generation._make_proactive_llm(
            config, live_consent_check=live, vision_consent_required=True,
        )
        assert create.await_args.args[0] == 'text-test'
        assert read.await_count == 2, 'checked before and after client creation'
    else:
        with pytest.raises(PermissionError):
            await generation._make_proactive_llm(
                config, live_consent_check=live, vision_consent_required=True,
            )
        create.assert_not_awaited()


@pytest.mark.asyncio
async def test_unified_phase1_withholds_window_text_after_revocation(monkeypatch):
    from utils import preferences

    monkeypatch.setattr(
        preferences, 'aload_global_conversation_settings',
        AsyncMock(return_value={'proactiveVisionEnabled': True}),
    )
    create = AsyncMock()
    monkeypatch.setattr(generation, 'create_chat_llm_async', create)
    config = generation.ProactiveModelConfig(
        conversation_model='text-test', conversation_base_url=None,
        conversation_api_key='synthetic', conversation_provider_type=None,
    )

    parsed = await generation._run_unified_phase1(
        model_config=config, proactive_lang='zh', character_name='Yui', master_name='博士',
        merged_web_content='--- 窗口 ---\nEditor', memory_context='', recent_chats_section='',
        has_music_task=False, has_meme_task=False,
        live_consent_check=lambda: False, vision_consent_required=True,
    )

    assert parsed == {'web': None, 'music_keyword': None, 'meme_keyword': None}
    create.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("client_kind", ["openai", "anthropic"])
@pytest.mark.parametrize("change", ["disable", "off-on", "privacy", "unreadable", "retired", "allow", "window"])
async def test_phase2_cache_retry_rechecks_vision_consent(monkeypatch, change, client_kind):
    """Reject the first marked request after changing consent, before the first chunk."""
    from contextlib import asynccontextmanager
    from tests.unit.test_prompt_cache_wave0_contract import DASHSCOPE_URL, _FakeAPIError, create_chat_llm

    mgr = _FakeManager()
    mgr._proactive_vision_enabled = True
    mgr._proactive_vision_revocation_epoch = 7
    requests = []

    async def settings(*, strict):
        assert strict
        if requests and change == "unreadable":
            raise OSError("settings unavailable")
        return {"proactiveVisionEnabled": not (requests and change == "privacy")}

    async def reject(**payload):
        requests.append(payload)
        if change in ("disable", "window"):
            mgr._proactive_vision_enabled = False
        if change == "off-on":
            mgr._proactive_vision_revocation_epoch += 1
        raise _FakeAPIError("Unsupported field: cache_control", status_code=400)

    @asynccontextmanager
    async def stream(**payload):
        yield await reject(**payload)

    async def make_client(*args, **kwargs):
        if client_kind == "openai":
            llm = create_chat_llm("qwen3.8-flash", DASHSCOPE_URL, "k", explicit_cache=True)
            llm._aclient.chat.completions.create = reject
        else:
            llm = create_chat_llm(
                "gateway-model", "https://gateway.example.com", "k", provider_type="anthropic",
                explicit_cache=True,
            )
            llm._aclient.messages.stream = stream
        return llm

    monkeypatch.setattr("utils.preferences.aload_global_conversation_settings", settings)
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *a, **kw: False)
    monkeypatch.setattr(generation, "create_chat_llm_async", make_client)
    reply = Mock()
    output = await generation._run_phase2_generation(
        mgr=mgr, proactive_sid="proactive-sid",
        model_config=generation.ProactiveModelConfig(
            conversation_model="fake-model", conversation_base_url=None,
            conversation_api_key="fake-key", conversation_provider_type=None,
            vision_model="fake-vision", vision_api_key="fake-key",
        ),
        character_name="兰兰", proactive_lang="zh", master_name="博士", system_prompt="system",
        dynamic_context="window title", screenshot_b64=None if change == "window" else "YWJj",
        vision_consent_required=change == "window", focus_thinking=False, expects_source_tag=False,
        active_channels=[], selected_music_link=None, selected_meme_link=None, music_content=None,
        meme_content=None, is_playing_music=False, music_cooldown=False,
        vision_consent_epoch=7, round_is_current=lambda: not (requests and change == "retired"),
        on_model_reply=reply,
    )
    assert requests and "cache_control" in str(requests[0])
    assert ("YWJj" in str(requests[0])) is (change != "window")
    assert "window title" in str(requests[0])
    assert len(requests) == (2 if change == "allow" else 1)
    if change == "allow":
        assert "cache_control" not in str(requests[1]) and "YWJj" in str(requests[1])
    reply.assert_not_called()
    assert output.result is not None
    mgr.handle_new_message.assert_awaited_once()


# ---------------------------------------------------------------------------
# Merged from test_proactive_text_retry.py
# ---------------------------------------------------------------------------

# The first text attempt can be superseded before it yields a chunk.

from types import SimpleNamespace

import pytest

from main_logic.proactive_chat import contracts, generation
from main_logic.proactive_chat.attention import Opportunity, ProactiveDispatch
from main_logic.role_runtime import composition, runtime
from main_logic.session_state import SessionStateMachine


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled, interrupted", [(True, True), (True, False), (False, True)])
async def test_text_retry_rechecks_the_original_opening(monkeypatch, enabled, interrupted):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = SimpleNamespace(
        lanlan_name="Yui", character_basic_config={"Yui": {"_reserved": {"character_uid": "a" * 32}}},
        state=SessionStateMachine("Yui"), last_user_engagement_time=None, last_user_message_time=None,
        current_speech_id="s", is_active=False,
    )
    opening = Opportunity.capture(mgr)
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, opening.current) if opening else None
    assert (dispatch is not None) is enabled

    async def synthetic_stream(*, before_cache_retry, **kwargs):
        # No first chunk yet. The speech claim alone still looks current.
        if interrupted:
            runtime.interrupt(mgr)
        if not enabled:
            assert before_cache_retry is None
        retry = before_cache_retry is None or await before_cache_retry()
        return generation.Phase2Generation(result=contracts.ProactiveChatResult(body={"retry": retry}))

    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: False)
    monkeypatch.setattr(generation, "_generate_phase2_stream", synthetic_stream)
    try:
        output = await generation._run_phase2_generation(
            dispatch=dispatch, round_is_current=lambda: True, mgr=mgr, proactive_sid="s",
            model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
            character_name="Yui", proactive_lang="en", master_name="Local", system_prompt="test",
            dynamic_context="", screenshot_b64=None, focus_thinking=False, expects_source_tag=True,
            active_channels=[], selected_music_link=None, selected_meme_link=None, music_content=None,
            meme_content=None, is_playing_music=False, music_cooldown=False,
        )
        assert output.result.body["retry"] is (not enabled or not interrupted)
    finally:
        await runtime.close_all([mgr])
