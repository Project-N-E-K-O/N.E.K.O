"""Private memory prompt windows do not change the persistent message."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from memory.dialogue_window import OMISSION, dialogue_window
from memory.recent import CompressedRecentHistoryManager, _render_review_message_content
from utils.llm_client import AIMessage, HumanMessage, messages_to_dict
from utils.tokenize import count_tokens, truncate_head_tail_tokens


pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _runtime(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")


def _long(line):
    return "开头。" + "树叶慢慢落下。" * 75 + line + "它又飞起来了。" * 75 + "结尾。"


@pytest.mark.parametrize("kind", [HumanMessage, AIMessage])
@pytest.mark.parametrize("pair", ["“”", "「」", "『』", "«»", '""'])
@pytest.mark.parametrize("parts", [False, True])
def test_quoted_window(kind, pair, parts):
    a, b = pair
    line = f"这是个故事。开头是{a}萤火灯{b}。下次说{a}纸船也想晒月亮{b}。别在工作时提。"
    raw = _long(line)
    msg = kind(content=[{"type": "text", "text": raw}] if parts else raw)
    before = messages_to_dict([msg])
    reader = object.__new__(CompressedRecentHistoryManager)
    view = reader._render_message_content(msg)
    assert view.startswith("开头") and view.endswith("结尾。")
    assert line in view and view.count(OMISSION) == 2
    assert count_tokens(view) <= 500
    assert _render_review_message_content(msg) == (view, True)
    assert _render_review_message_content(before[0]) == (view, True)
    assert reader._summary_prompt_locale_text([msg]) == view
    assert messages_to_dict([msg]) == before


def test_middle_is_not_an_independent_fact():
    raw = _long("他提到“雨”。我没有答应。")
    before = truncate_head_tail_tokens(raw, 250, 250)
    assert "他提到“雨”。我没有答应。" in dialogue_window(HumanMessage(raw), raw, 500)
    for msg in (
        HumanMessage(raw, metadata={"source": "game_archive_tail"}),
        HumanMessage(raw, metadata={"source": "theater_numeric_v2"}),
        HumanMessage(raw, additional_kwargs={"memory_line_context": "live_vision"}),
        HumanMessage([{"type": "text", "text": raw}, {"type": "image_url"}]),
    ):
        assert dialogue_window(msg, raw, 500) == before
    for value in (_long("无法承担。"), _long("“上次”。" + "很久以后。" * 80 + "“改口”。")):
        assert dialogue_window(HumanMessage(value), value, 500) == truncate_head_tail_tokens(value, 250, 250)
    assert dialogue_window(HumanMessage(raw), raw, 24) == truncate_head_tail_tokens(raw, 12, 12)


def test_near_tail_retraction_remains_visible():
    cancellation = "我撤回这项约定，不用照做。"
    raw = (" a" * 360 + "。这是故事。请在我回来时复述“" + "等你回来" * 17 +
           "”。结束了。" + " b" * 80 + "。" + cancellation + " x" * 206)
    previous = truncate_head_tail_tokens(raw, 250, 250)
    assert cancellation in previous
    result = dialogue_window(HumanMessage(raw), raw, 500)
    assert "等你回来" in result
    assert result.endswith(previous.split(OMISSION)[-1]) and cancellation in result
    assert count_tokens(result) <= 500


@pytest.mark.parametrize("setting", [None, "0", "1"])
def test_summary_and_review_follow_runtime_switch(monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    quote = "他提到“雨”。我没有答应。"
    raw = _long(quote)
    msg = HumanMessage(raw)
    reader = object.__new__(CompressedRecentHistoryManager)
    view = reader._render_message_content(msg)
    if setting == "0":
        assert view == truncate_head_tail_tokens(raw, 250, 250)
    else:
        assert quote in view and view.count(OMISSION) == 2
    assert _render_review_message_content(msg) == (view, True)
    assert reader._summary_prompt_locale_text([msg]) == view


@pytest.mark.asyncio
async def test_review_projects_quoted_sentence_but_persists_original(tmp_path, monkeypatch):
    from memory import recent
    from tests.unit.test_memory_pr5a_recent_cache_threadsafe import _make_manager, _read_recent, _write_recent

    monkeypatch.setattr(recent, "assert_cloudsave_writable", lambda *args, **kwargs: None)
    manager, name = _make_manager(tmp_path)
    quote = "她说“明天早起”。我没有答应。"
    raw = _long(quote)
    source = [HumanMessage("开场"), HumanMessage(raw), AIMessage("收到"), HumanMessage("再见")]
    path = manager.log_file_path[name]
    _write_recent(path, source)
    preview, truncated = _render_review_message_content(source[1])
    assert truncated and quote in preview
    prompts = []

    class Echo:
        async def ainvoke(self, prompt, **kwargs):
            prompts.append(prompt)
            reply = [
                {"source_index": i, "role": name if m.type == "ai" else "Alex",
                 "content": preview if i == 1 else m.content}
                for i, m in enumerate(source)
            ]
            payload = {"explanation": "保留原句", "corrected_dialogue": reply}
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            pass

    manager._get_review_llm = lambda *args, **kwargs: Echo()
    status, _ = await manager.review_history(name, snapshot=list(source))
    assert status == "patched"
    assert len(prompts) == 1 and quote in prompts[0] and raw not in prompts[0]
    assert _read_recent(path)[1].content == raw

@pytest.mark.asyncio
@pytest.mark.parametrize("setting", [None, "0", "1"])
@pytest.mark.parametrize("parts_kind", ["plain", "split", "mixed"])
async def test_archived_turn_to_fact_prompt_keeps_correction_in_one_part_only(tmp_path, monkeypatch, setting, parts_kind):
    from app.memory_server.rows import _extract_role_tagged_messages_from_rows
    from tests.unit.test_fact_extraction_spoken_time import _store
    from utils.llm_client import convert_to_messages

    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    quote = "不是“蓝色”。换成“棕色”。"
    raw = _long(quote)
    cut = raw.index("色”。")
    parts = [raw[:cut], raw[cut:]] if parts_kind == "split" else [raw]
    blocks = [{"type": "text", "text": part} for part in parts]
    if parts_kind == "mixed":
        blocks.append({"type": "image_url"})
    message = HumanMessage(blocks)
    original = messages_to_dict([message])[0]
    untouched = deepcopy(original)
    rows = [(1710000000, "dialog", original)]
    messages = convert_to_messages(_extract_role_tagged_messages_from_rows(rows))
    store = _store(tmp_path)
    prompts = []

    async def capture(prompt, *_args, **_kwargs):
        prompts.append(prompt)
        return []

    monkeypatch.setattr(store, "_allm_call_with_retries", capture)
    monkeypatch.setattr("memory.facts.get_global_language_full", lambda: "zh-CN")
    assert await store.aextract_facts_and_detect_signals("小天", messages, judge=False) == ([], [], [])
    assert len(prompts) == 1 and "[SOURCE 1]" in prompts[0]
    assert (quote in prompts[0]) == (setting in (None, "1") and parts_kind == "plain")
    assert messages[0].content == raw
    assert original == untouched
    assert ("memory_multipart" in messages[0].additional_kwargs) == (setting in (None, "1") and parts_kind != "plain")


def test_fair_share_reselects_from_the_original():
    from memory.long_term_sync import retirement_source_prompt

    raw = _long("不是“蓝色”。换成“棕色”。")
    messages = [HumanMessage(raw), AIMessage(raw)]
    result, _ = retirement_source_prompt(
        None, messages, "", {}, private_dialogue=True,
        per_message_max_tokens=500, total_max_tokens=720,
    )
    assert result.count("不是“蓝色”。换成“棕色”。") == 2
    assert result.count(OMISSION) == 4 and "[SOURCE 2]" in result
    assert count_tokens(result) <= 720
