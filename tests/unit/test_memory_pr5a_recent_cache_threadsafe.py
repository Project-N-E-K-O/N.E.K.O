# -*- coding: utf-8 -*-
"""Regression and contract tests for PR 5a (Group 6): recent compression/review
hardening, code-block fence parsing, tail-preserving segmented fallback,
tightened nested retries, lossless per-message review bounds, and thread-safe
timestamp formatting.
"""
from __future__ import annotations

import ast
import asyncio
import concurrent.futures
from datetime import datetime
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import pytest

from config.prompts import prompts_memory as prompts
from memory import recent as recent_module
from memory.recent import (
    CompressedRecentHistoryManager,
    _REVIEW_TRUNCATION_SEPARATOR,
    _parse_llm_json_response,
    review_context_token_count,
)
from utils import frontend_utils
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    messages_from_dict,
    messages_to_dict,
)
from utils.tokenize import (
    atruncate_tail_tokens,
    count_tokens,
    truncate_head_tail_tokens,
    truncate_tail_tokens,
    truncate_to_tokens,
)

LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


@pytest.fixture(autouse=True)
def _patch_cloudsave(monkeypatch):
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)


class _FakeConfig:
    def __init__(self, character_name: str, recent_path: str):
        self._character_name = character_name
        self._recent_path = recent_path

    async def aget_character_data(self):
        return (None, None, None, None, {}, None, None, None, {self._character_name: self._recent_path})


def _make_manager(tmp_path: Path, character_name: str = "Xiaoba") -> tuple[CompressedRecentHistoryManager, str]:
    recent_path = str(tmp_path / "recent.json")
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = _FakeConfig(character_name, recent_path)
    mgr.max_history_length = 4
    mgr.compress_threshold = 5
    mgr.log_file_path = {character_name: recent_path}
    mgr.name_mapping = {"human": "Alex", "ai": character_name, "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {character_name: []}
    mgr._aread_last_past_block_update_at = lambda _n: asyncio.sleep(0, result=None)
    mgr._awrite_last_past_block_update_at = lambda _n: asyncio.sleep(0, result=None)
    return mgr, character_name


def _write_recent(path: str, messages: list) -> None:
    Path(path).write_text(
        json.dumps(messages_to_dict(messages), ensure_ascii=False),
        encoding="utf-8",
    )


def _read_recent(path: str) -> list:
    return messages_from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


# ── 1. Thread-safe get_timestamp without locale.setlocale ───────────────────


def test_get_timestamp_uses_no_locale_mutation():
    src = Path(frontend_utils.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "locale" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "locale"
        elif isinstance(node, ast.Attribute):
            assert node.attr != "setlocale"


@pytest.mark.parametrize(
    ("dt", "expected"),
    [
        (datetime(2025, 12, 14, 12, 27), "Sunday, December 14, 2025 at 12:27 PM"),
        (datetime(2026, 1, 5, 0, 5), "Monday, January 05, 2026 at 12:05 AM"),
        (datetime(2026, 7, 3, 9, 4), "Friday, July 03, 2026 at 09:04 AM"),
        (datetime(2026, 11, 30, 23, 59), "Monday, November 30, 2026 at 11:59 PM"),
    ],
)
def test_get_timestamp_formats_fixed_english_dates(monkeypatch, dt: datetime, expected: str):
    class _FixedDatetime:
        @classmethod
        def now(cls):
            return dt

    monkeypatch.setattr(frontend_utils, "datetime", _FixedDatetime)
    assert frontend_utils.get_timestamp() == expected


def test_get_timestamp_concurrent_threads_safe():
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: frontend_utils.get_timestamp(), range(64)))
    assert len(results) == 64
    assert all(" at " in item and (item.endswith(" AM") or item.endswith(" PM")) for item in results)


# ── 2. Tail-preserving token truncation ─────────────────────────────────────


def test_truncate_tail_tokens_keeps_newest_suffix():
    text = " ".join(f"tok{i}" for i in range(80))
    out = truncate_tail_tokens(text, 15)
    assert count_tokens(out) <= 15
    assert "tok79" in out
    assert "tok0 " not in out
    assert truncate_tail_tokens("short", 20) == "short"
    assert truncate_tail_tokens("short", 0) == ""
    assert truncate_tail_tokens("", 20) == ""


def test_truncate_tail_tokens_heuristic_fallback(monkeypatch):
    from utils import tokenize as tok_mod

    monkeypatch.setattr(tok_mod, "_get_encoder", lambda _enc: None)
    text = "旧前缀记录一二三四五六七八九十，最新结尾保留目标"
    out = truncate_tail_tokens(text, 18)
    assert tok_mod._count_tokens_heuristic(out) <= 18
    assert out.endswith("保留目标")
    assert "旧前缀" not in out


def test_truncate_tail_tokens_strips_split_utf8_leading_replacement():
    # Multi-byte CJK and emoji characters frequently span adjacent BPE tokens;
    # slicing from the tail across every small budget must never leak U+FFFD.
    text = "旧聊天前缀😀🎉🔥中文内容一二三四五六七八九十最新结尾保留"
    for budget in range(1, 25):
        out = truncate_tail_tokens(text, budget)
        assert "\ufffd" not in out, f"budget={budget} leaked replacement char: {out!r}"
        assert text.endswith(out), f"budget={budget} broke suffix invariant: {out!r}"
        assert count_tokens(out) <= budget


def test_truncate_tail_tokens_repairs_boundary_even_when_earlier_text_has_ufffd():
    # Earlier genuine U+FFFD in the dropped prefix must not prevent stripping
    # orphan UTF-8 continuation bytes at a mid-codepoint tail cut.
    suffix_body = "😀🎉🔥🚀中文内容一二三四五六七八九十最新结尾"
    text = "早期异常字符\ufffd历史前缀" * 3 + suffix_body
    for budget in range(1, 28):
        out = truncate_tail_tokens(text, budget)
        assert text.endswith(out), f"budget={budget} not a true suffix: {out!r}"
        assert count_tokens(out) <= budget
        if len(out) <= len(suffix_body):
            assert "\ufffd" not in out, f"budget={budget} leaked spurious U+FFFD: {out!r}"


def test_truncate_tail_tokens_preserves_genuine_ufffd_in_retained_suffix():
    # Genuine U+FFFD inside the retained suffix starts on a valid UTF-8 lead
    # byte (0xEF) and must be preserved intact while maintaining the suffix invariant.
    tail_part = "保留段中的\ufffd真实字符结尾"
    text = "很长的旧对话前缀一二三四五六七八九十" * 10 + tail_part
    budget = count_tokens(tail_part) + 4
    out = truncate_tail_tokens(text, budget)
    assert text.endswith(out)
    assert tail_part in out
    assert "\ufffd" in out
    assert count_tokens(out) <= budget


@pytest.mark.asyncio
async def test_atruncate_tail_tokens_matches_sync():
    text = " ".join(f"word{i}" for i in range(60))
    assert await atruncate_tail_tokens(text, 12) == truncate_tail_tokens(text, 12)


# ── 3. Code-block fence parsing across all 3 LLM JSON sites ─────────────────


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps({"summary": "讨论了这段代码：\n```python\nprint(1)\n```\n随后结束。"}, ensure_ascii=False),
        "```json\n"
        + json.dumps({"summary": "代码：\n```python\nx = 1\n```\n结论完成。"}, ensure_ascii=False)
        + "\n```",
        "```JSON\n"
        + json.dumps({"summary": "大写标签\n```js\nalert(1)\n```"}, ensure_ascii=False)
        + "\n```",
        "好的，下面是结果：\n```json\n"
        + json.dumps({"summary": "前文\n```bash\necho hi\n```\n后文"}, ensure_ascii=False)
        + "\n```\n说明结束。",
        '```json {"summary": "单行围栏内容"} ```',
        'Here is the result: ```json {"summary":"remember this"} ```',
        'Sure! ```json\n{"summary": "a"}\n```',
        'Sure! ```json\n{"summary": "code:\\n```python\\nprint(1)\\n```"}\n```',
        'Result: ```{"summary":"compact"}``` thanks!',
        'Note: ```ignore``` Output: ```json {"summary": "code: ```py\\nprint(1)\\n```"} ``` done.',
        '```json\n{"summary": "longer closing fence"}\n````',
        '```json {"summary": "inline longer close"} ````',
        'Here:\n```json\n{"summary": "line fence longer close"}\n````\ntrailing note',
        'Result: ```json {"summary": "inline prose longer close"} ```` thanks!',
        '````json\n{"summary": "nested ```py\\nprint(1)\\n``` inside 4-tick"}\n`````',
    ],
)
def test_parse_llm_json_response_preserves_embedded_code_blocks(raw: str):
    parsed = _parse_llm_json_response(raw)
    assert isinstance(parsed, dict)
    assert "summary" in parsed
    assert parsed["summary"]


def test_parse_llm_json_response_bounds_line_fence_attempts_and_bytes(monkeypatch):
    real_loads = recent_module.robust_json_loads
    calls = 0

    def _counting_loads(value: str):
        nonlocal calls
        calls += 1
        return real_loads(value)

    monkeypatch.setattr(recent_module, "robust_json_loads", _counting_loads)

    # 1. Valid raw JSON with fences still succeeds on the very first direct parse.
    raw_valid = json.dumps({"summary": "```py\nprint(1)\n```"}, ensure_ascii=False)
    assert _parse_llm_json_response(raw_valid) == {"summary": "```py\nprint(1)\n```"}
    assert calls == 1

    # 2. Hundreds of standalone fence lines with invalid JSON must hit the shared
    #    attempt cap rather than enumerating O(N^2) candidates.
    calls = 0
    adversarial = "prefix\n" + "".join(f"```\nnot-json-{i}\n" for i in range(120)) + "```\n"
    with pytest.raises(Exception):
        _parse_llm_json_response(adversarial)
    assert calls <= 1 + recent_module._MAX_FENCE_PARSE_ATTEMPTS

    # 3. Shared cumulative byte cap stops enumeration early even below attempt cap.
    monkeypatch.setattr(recent_module, "_MAX_FENCE_PARSE_BYTES", 512)
    calls = 0
    chunked = "intro\n" + "".join(f"```json\n{'x' * 300}-{i}\n```\n" for i in range(10))
    with pytest.raises(Exception):
        _parse_llm_json_response(chunked)
    assert calls <= 2


@pytest.mark.asyncio
async def test_all_three_recent_json_sites_preserve_embedded_code_blocks(tmp_path):
    mgr, name = _make_manager(tmp_path)
    embedded_summary = "用户贴了代码：\n```python\ndef f():\n    return 42\n```\n两人确认无误。"
    fenced_summary_resp = f"```json\n{json.dumps({'summary': embedded_summary}, ensure_ascii=False)}\n```"

    class _FixedLLM:
        def __init__(self, body: str):
            self._body = body

        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            return SimpleNamespace(content=self._body)

        async def aclose(self):
            return None

    # Site 1: _invoke_summary_llm
    mgr._get_llm = lambda: _FixedLLM(fenced_summary_resp)
    s1 = await mgr._invoke_summary_llm("prompt")
    assert s1 == embedded_summary

    # Site 2: further_compress
    s2 = await mgr.further_compress(embedded_summary)
    assert s2 == embedded_summary

    # Site 3: review_history
    snapshot = [
        HumanMessage(content="看看这段代码"),
        AIMessage(content="```python\nprint(1)\n```"),
        HumanMessage(content="行"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)
    review_payload = json.dumps(
        {
            "explanation": "保留代码块",
            "corrected_dialogue": [
                {"source_index": 0, "role": "Alex", "content": "看看这段代码"},
                {"source_index": 1, "role": name, "content": "```python\nprint(1)\n```"},
                {"source_index": 2, "role": "Alex", "content": "行"},
            ],
        },
        ensure_ascii=False,
    )
    mgr._get_review_llm = lambda *_a, **_kw: _FixedLLM(f"```json\n{review_payload}\n```")
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"
    saved = _read_recent(mgr.log_file_path[name])
    assert saved[1].content == "```python\nprint(1)\n```"


# ── 4. _segmented_compress: newest tail fallback & reduce locale_text ───────


@pytest.mark.asyncio
async def test_segmented_compress_overflow_keeps_newest_tail(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 12)

    chunks_seen = 0

    async def _fake_invoke(_prompt: str, **_kwargs: Any):
        nonlocal chunks_seen
        chunks_seen += 1
        # Emit an oversized intermediate summary so reduce cannot shrink below 12 tokens.
        return f"SEGMENT_{chunks_seen} " + ("filler " * 14) + f"END_{chunks_seen}"

    mgr._invoke_summary_llm = _fake_invoke
    msgs = [HumanMessage(content=f"turn {i} alpha beta gamma delta") for i in range(4)]
    merged = await mgr._segmented_compress(msgs, name, detailed=False)
    assert merged is not None
    assert count_tokens(merged) <= 12
    assert f"END_{chunks_seen}" in merged
    assert "SEGMENT_1" not in merged


@pytest.mark.asyncio
async def test_segmented_compress_reduce_stage_uses_user_locale_text(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 25)

    prompts_seen: list[str] = []
    call_idx = 0

    async def _fake_invoke(prompt: str, **_kwargs: Any):
        nonlocal call_idx
        call_idx += 1
        prompts_seen.append(prompt)
        # First 4 calls are map chunks: emit Chinese-heavy intermediate summaries
        # (~10 tokens each so 2 fit in a reduce batch of 25, forcing a reduce step).
        if call_idx <= 4:
            return f"中段摘要{call_idx}甲乙丙丁"
        return "short"

    mgr._invoke_summary_llm = _fake_invoke
    # User messages are strictly English, so reduce prompt must stay English
    # even though intermediate summaries contain Chinese characters.
    msgs = [
        HumanMessage(content=f"Please remember English message number {i} about our trip planning today.")
        for i in range(4)
    ]
    await mgr._segmented_compress(msgs, name, detailed=False)
    assert len(prompts_seen) >= 5, "expected map + reduce calls"
    reduce_prompts = prompts_seen[4:]
    assert all("Please summarize the following conversation" in p for p in reduce_prompts)


@pytest.mark.asyncio
async def test_segmented_compress_ai_only_chunk_falls_back_to_overall_user_locale(tmp_path, monkeypatch):
    """A map chunk containing only English AI quotes must keep the Chinese user locale."""
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 30)

    prompts_seen: list[str] = []

    async def _fake_invoke(prompt: str, **_kwargs: Any):
        prompts_seen.append(prompt)
        return "简短中文摘要"

    mgr._invoke_summary_llm = _fake_invoke
    msgs = [
        HumanMessage(content="今天帮我翻译几段英文资料，先看第一段，顺便整理一下重点吧。"),
        AIMessage(
            content=(
                "Here is the English excerpt discussing distributed consensus algorithms, "
                "replicated state machines, leader election timeouts, and log compaction."
            )
        ),
        AIMessage(
            content=(
                "The second English paragraph explains snapshot transfer, Raft membership "
                "changes, and linearizable reads across multiple availability zones."
            )
        ),
    ]
    await mgr._segmented_compress(msgs, name, detailed=False)
    assert len(prompts_seen) >= 2, "expected at least one AI-only chunk after the Chinese user turn"
    assert all("请总结以下对话内容" in p for p in prompts_seen), (
        "AI-only English chunks must inherit the Chinese overall user locale instead of drifting to English"
    )


# ── 5. Tightened nested retries & 4xx fast-fail ─────────────────────────────


@pytest.mark.asyncio
async def test_compress_history_tightens_nested_stage1_stage2_retries(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "MAX_SUMMARY_TOKENS", 10)

    stage1_calls = 0
    stage2_calls = 0
    oversized = "word " * 80

    class _StageLLM:
        async def ainvoke(self, prompt: str, **kwargs: Any):
            nonlocal stage1_calls, stage2_calls
            if "max_completion_tokens" in kwargs:
                stage2_calls += 1
                return SimpleNamespace(content="not-json")
            stage1_calls += 1
            return SimpleNamespace(content=json.dumps({"summary": oversized}))

        async def aclose(self):
            return None

    mgr._get_llm = lambda: _StageLLM()
    result = await mgr.compress_history([HumanMessage(content="hello")], name)
    assert result is None
    # Attempt 0: 1 Stage-1 + 2 Stage-2 retries; Attempt 1: 1 Stage-1 (still oversized → stop).
    assert stage1_calls == 2
    assert stage2_calls == 2
    assert stage1_calls + stage2_calls == 4


@pytest.mark.asyncio
async def test_summary_and_further_compress_fail_fast_on_4xx(tmp_path):
    mgr, _name = _make_manager(tmp_path)

    class _ClientError(Exception):
        status_code = 401

    class _BoomLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            self.calls += 1
            raise _ClientError("Unauthorized")

        async def aclose(self):
            return None

    llm1 = _BoomLLM()
    mgr._get_llm = lambda: llm1
    assert await mgr._invoke_summary_llm("prompt") is None
    assert llm1.calls == 1

    llm2 = _BoomLLM()
    mgr._get_llm = lambda: llm2
    assert await mgr.further_compress("summary text") is None
    assert llm2.calls == 1


@pytest.mark.asyncio
async def test_invoke_summary_llm_rejects_json_list_cleanly(tmp_path):
    mgr, _name = _make_manager(tmp_path)

    class _ListLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            self.calls += 1
            return SimpleNamespace(content='["summary"]')

        async def aclose(self):
            return None

    llm = _ListLLM()
    mgr._get_llm = lambda: llm
    assert await mgr._invoke_summary_llm("prompt") is None
    assert llm.calls == 3


# ── 6. review_history per-message token cap without truncating disk ─────────


@pytest.mark.asyncio
async def test_review_history_caps_oversized_message_in_prompt_and_restores_verbatim(tmp_path):
    mgr, name = _make_manager(tmp_path)
    middle_secret = "UNIQUE_MIDDLE_PAYLOAD_MUST_SURVIVE"
    huge_text = ("head_segment " * 320) + middle_secret + (" tail_segment" * 320)
    snapshot = [
        HumanMessage(content="普通开场"),
        HumanMessage(content=huge_text),
        AIMessage(content="好的，收到了。"),
        HumanMessage(content="谢谢"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    captured_prompts: list[str] = []

    class _EchoReviewLLM:
        async def ainvoke(self, prompt: str, **_kwargs: Any):
            captured_prompts.append(prompt)
            # Simulate LLM echoing back a truncated/edited preview for source_index=1.
            payload = {
                "explanation": "保留长消息",
                "corrected_dialogue": [
                    {"source_index": 0, "role": "Alex", "content": "普通开场"},
                    {"source_index": 1, "role": "Alex", "content": f"head_segment {_REVIEW_TRUNCATION_SEPARATOR} tail_segment"},
                    {"source_index": 2, "role": name, "content": "好的，收到了。"},
                    {"source_index": 3, "role": "Alex", "content": "谢谢"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _EchoReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"
    assert len(captured_prompts) == 1
    assert middle_secret not in captured_prompts[0], "oversized middle must be truncated in prompt"
    assert _REVIEW_TRUNCATION_SEPARATOR in captured_prompts[0]

    saved = _read_recent(mgr.log_file_path[name])
    assert saved[1].content == huge_text
    assert middle_secret in saved[1].content
    assert _REVIEW_TRUNCATION_SEPARATOR not in saved[1].content

    # Breaker metric must also stay bounded instead of counting the full raw paste.
    bounded_tokens = await review_context_token_count(snapshot)
    raw_tokens = count_tokens(huge_text)
    assert bounded_tokens < raw_tokens


@pytest.mark.asyncio
async def test_review_history_restores_oversized_message_when_source_index_omitted(tmp_path):
    mgr, name = _make_manager(tmp_path)
    middle_secret = "OMITTED_INDEX_MIDDLE_SECRET"
    huge_text = ("prefix_block " * 320) + middle_secret + (" suffix_block" * 320)
    snapshot = [
        HumanMessage(content="hi 1"),
        HumanMessage(content=huge_text),
        AIMessage(content="ok 1"),
        HumanMessage(content="hi 2"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _LegacyReviewLLM:
        async def ainvoke(self, prompt: str, **_kwargs: Any):
            # Extract the exact truncated preview shown in prompt for [source_index=1].
            marker = "[source_index=1] Alex: "
            start = prompt.index(marker) + len(marker)
            end = prompt.index("\n\n[source_index=2]", start)
            shown_preview = prompt[start:end]
            # Omit source_index entirely (legacy unsynced response).
            payload = {
                "explanation": "legacy response without source_index",
                "corrected_dialogue": [
                    {"role": "Alex", "content": "hi 1"},
                    {"role": "Alex", "content": shown_preview},
                    {"role": name, "content": "ok 1"},
                    {"role": "Alex", "content": "hi 2"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _LegacyReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"
    saved = _read_recent(mgr.log_file_path[name])
    assert saved[1].content == huge_text


@pytest.mark.asyncio
async def test_review_history_allows_deleting_oversized_ai_message(tmp_path):
    mgr, name = _make_manager(tmp_path)
    huge_monologue = "internal strategy " * 400
    snapshot = [
        HumanMessage(content="hi 1"),
        AIMessage(content=huge_monologue),
        AIMessage(content="正常回复"),
        HumanMessage(content="hi 2"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _DeleteReviewLLM:
        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            payload = {
                "explanation": "delete exposed monologue",
                "corrected_dialogue": [
                    {"source_index": 0, "role": "Alex", "content": "hi 1"},
                    {"source_index": 2, "role": name, "content": "正常回复"},
                    {"source_index": 3, "role": "Alex", "content": "hi 2"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _DeleteReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"
    saved = _read_recent(mgr.log_file_path[name])
    assert [m.content for m in saved] == ["hi 1", "正常回复", "hi 2"]


@pytest.mark.asyncio
async def test_review_history_fails_closed_when_truncated_message_unattributed(tmp_path):
    mgr, name = _make_manager(tmp_path)
    huge_1 = ("alpha_one " * 320) + "MIDDLE_A" + (" omega_one" * 320)
    huge_2 = ("alpha_two " * 320) + "MIDDLE_B" + (" omega_two" * 320)
    snapshot = [
        HumanMessage(content=huge_1),
        AIMessage(content="r1"),
        HumanMessage(content=huge_2),
        AIMessage(content="r2"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _AmbiguousRewriteLLM:
        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            # Omit source_index and paraphrase both oversized human rows so neither
            # matches verbatim or uniquely by elimination.
            payload = {
                "explanation": "ambiguous rewrite",
                "corrected_dialogue": [
                    {"role": "Alex", "content": "rewritten truncated A"},
                    {"role": name, "content": "r1"},
                    {"role": "Alex", "content": "rewritten truncated B"},
                    {"role": name, "content": "r2"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _AmbiguousRewriteLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "failed"
    saved = _read_recent(mgr.log_file_path[name])
    assert saved[0].content == huge_1
    assert saved[2].content == huge_2


@pytest.mark.asyncio
async def test_review_history_normal_memo_editable_oversized_memo_preserved(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "RECENT_MEMO_INPUT_MAX_TOKENS", 40)
    middle_secret = "HUGE_MEMO_MIDDLE_INTACT"
    huge_memo = "先前对话的备忘录: " + ("背景记录 " * 40) + middle_secret + (" 尾部记录" * 40)
    snapshot = [
        SystemMessage(content=huge_memo),
        HumanMessage(content="u1"),
        AIMessage(content="a1"),
        HumanMessage(content="u2"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _MemoReviewLLM:
        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            payload = {
                "explanation": "keep memo",
                "corrected_dialogue": [
                    {"source_index": 0, "role": "SYSTEM_MESSAGE", "content": "先前对话的备忘录: 被截断的摘要"},
                    {"source_index": 1, "role": "Alex", "content": "u1"},
                    {"source_index": 2, "role": name, "content": "a1"},
                    {"source_index": 3, "role": "Alex", "content": "u2"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _MemoReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"
    saved = _read_recent(mgr.log_file_path[name])
    assert saved[0].content == huge_memo


@pytest.mark.asyncio
async def test_review_history_restored_truncated_message_preserves_additional_kwargs_and_sync_metadata(
    tmp_path, monkeypatch,
):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr(recent_module, "RECENT_PER_MESSAGE_MAX_TOKENS", 30)
    middle_secret = "SCREEN_SHARE_LONG_PAYLOAD_MIDDLE_INTACT"
    huge_screen_msg = (
        ("屏幕分享前缀日志 " * 30) + middle_secret + (" 屏幕分享尾部日志" * 30)
    )
    snapshot = [
        HumanMessage(
            content=huge_screen_msg,
            additional_kwargs={"memory_line_context": "screen_share"},
            metadata={
                "recent_memory_id": "mem-screen-1",
                "chat_original_source": "screen",
            },
        ),
        AIMessage(
            content="收到啦，我来看看",
            metadata={"recent_memory_id": "mem-ai-1"},
        ),
        HumanMessage(
            content="再帮我看一眼",
            metadata={"recent_memory_id": "mem-user-2"},
        ),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _SyncReviewLLM:
        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            payload = {
                "explanation": "keep truncated screen message and lightly polish ai reply",
                "corrected_dialogue": [
                    {
                        "source_index": 0,
                        "role": "Alex",
                        "content": f"屏幕分享前缀日志{_REVIEW_TRUNCATION_SEPARATOR}屏幕分享尾部日志",
                    },
                    {"source_index": 1, "role": name, "content": "收到啦，这就帮你看"},
                    {"source_index": 2, "role": "Alex", "content": "再帮我看一眼"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _SyncReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"

    # Reload from disk to verify full persistence round-trip.
    reloaded = _read_recent(mgr.log_file_path[name])
    assert len(reloaded) == 3
    assert reloaded[0].content == huge_screen_msg
    assert reloaded[0].additional_kwargs == {"memory_line_context": "screen_share"}
    assert reloaded[0].metadata.get("recent_memory_id") == "mem-screen-1"
    assert reloaded[0].metadata.get("chat_original_source") == "screen"
    # Normal edited non-truncated message still updates cleanly.
    assert reloaded[1].content == "收到啦，这就帮你看"
    assert reloaded[1].additional_kwargs == {}
    assert reloaded[1].metadata.get("recent_memory_id") == "mem-ai-1"


def test_parse_llm_json_response_prioritizes_json_tagged_fences_after_many_code_blocks():
    # 12 prior code blocks produce > 32 bare-fence pairs if bare fences run first;
    # explicit ```json openings (line-level and inline) must be tried first.
    py_blocks = "".join(f"```python\nx = {i}\n```\n" for i in range(12))
    bare_blocks = "".join(f"```\nplain {i}\n```\n" for i in range(12))
    target = json.dumps({"summary": "found after many blocks"}, ensure_ascii=False)

    assert _parse_llm_json_response(
        f"Notes:\n{py_blocks}```json\n{target}\n```\n"
    ) == {"summary": "found after many blocks"}
    assert _parse_llm_json_response(
        f"{py_blocks}```json\n{target}\n```\n"
    ) == {"summary": "found after many blocks"}
    assert _parse_llm_json_response(
        f"Notes:\n{bare_blocks}```json\n{target}\n```\n"
    ) == {"summary": "found after many blocks"}
    assert _parse_llm_json_response(
        f"{py_blocks}Final output: ```json {target} ``` done."
    ) == {"summary": "found after many blocks"}

    # Enclosing untagged outer/top-level fence with trailing commentary must beat
    # an inline ```json example embedded inside its JSON string value.
    embedded_obj = {"summary": "We discussed ```json [1, 2] ``` and agreed to ship."}
    embedded_json = json.dumps(embedded_obj, ensure_ascii=False)
    assert _parse_llm_json_response(
        f"```\n{embedded_json}\n```\nTrailing commentary."
    ) == embedded_obj
    assert _parse_llm_json_response(
        f"Here is the summary:\n```\n{embedded_json}\n```\nTrailing commentary."
    ) == embedded_obj
    scalar_embedded = {"summary": "示例 ```json 123 ``` 结束"}
    assert _parse_llm_json_response(
        f"说明：\n```\n{json.dumps(scalar_embedded, ensure_ascii=False)}\n```"
    ) == scalar_embedded

    # Standalone explicit inline ```json outside unrelated untagged blocks must
    # take precedence over earlier untagged blocks (even > 32 untagged blocks).
    assert _parse_llm_json_response(
        'Notes:\n```\n123\n```\nFinal: ```json {"summary": "ok"} ```'
    ) == {"summary": "ok"}
    many_untagged = "".join(f"```\nnot-json-{i}\n```\n" for i in range(36))
    assert _parse_llm_json_response(
        f"Notes:\n{many_untagged}Final: ```json {target} ```"
    ) == {"summary": "found after many blocks"}

    # Enclosing untagged inline outer fence must beat an embedded ```json example.
    assert _parse_llm_json_response(
        f"Here is the summary: ```{embedded_json}``` trailing commentary."
    ) == embedded_obj

    # Nested ```json inside a top-level non-JSON block must stay skipped so the
    # subsequent real JSON block is returned instead of scalar 123.
    nested_in_py = (
        "Notes:\n```python\n```json\n123\n```\n```\n"
        '{"summary": "ok"}\n```'
    )
    assert _parse_llm_json_response(nested_in_py) == {"summary": "ok"}

    # Single-line inline ```json {...}``` format examples must not open a
    # top-level block and invert parity for the real answer block below.
    single_line_example = (
        'Format:\n```json {"summary": "example"}```\n'
        'Answer:\n```json\n{"summary": "real"}\n```\nbye'
    )
    assert _parse_llm_json_response(single_line_example) == {"summary": "real"}
    single_line_before_untagged = (
        'Format:\n```json {"summary": "example"}```\n'
        'Answer:\n```\n{"summary": "real"}\n```\nbye'
    )
    assert _parse_llm_json_response(single_line_before_untagged) == {"summary": "real"}
    assert _parse_llm_json_response(
        'Format:\n```json {"summary": "only"}```'
    ) == {"summary": "only"}
    assert _parse_llm_json_response(
        'Answer:\n```json {"summary": "same-line-open"}\n```'
    ) == {"summary": "same-line-open"}

    # Untagged top-level JSON container blocks must beat incidental inline
    # ```json snippets mentioned in surrounding prose (before or after).
    assert _parse_llm_json_response(
        'Here:\n```\n{"summary":"real"}\n```\nAlso e.g. ```json [5] ```'
    ) == {"summary": "real"}
    assert _parse_llm_json_response(
        'Use ```json {"a":1}``` style.\n```\n{"summary":"real"}\n```'
    ) == {"summary": "real"}

    # Outer fences with non-json language tags (e.g. ```jsonc / ```javascript)
    # plus trailing commentary must still return the full outer JSON rather than
    # an embedded inline ```json example inside a string value.
    for lang in ("jsonc", "javascript"):
        assert _parse_llm_json_response(
            f'```{lang}\n{{"summary": "We discussed ```json [1, 2] ``` ok"}}\n```\ntrailing'
        ) == {"summary": "We discussed ```json [1, 2] ``` ok"}

    # Leading many plain bare blocks at offset 0 (no prose header) must not
    # burn the attempt budget before reaching the trailing ```json block.
    assert _parse_llm_json_response(
        f"{many_untagged}```json\n{target}\n```\n"
    ) == {"summary": "found after many blocks"}

    # Attribute-style info strings (e.g. Pandoc ```{.python}, Quarto ```{python},
    # or ```[python]) must stay recognized as top-level code blocks so parity is
    # preserved for a subsequent untagged JSON block containing embedded ```json.
    for attr_info in ("{.python}", "{#demo .python}", "{python}", "[python]"):
        attr_response = (
            f"Notes:\n```{attr_info}\nprint(1)\n```\n"
            f"Answer:\n```\n{json.dumps(scalar_embedded, ensure_ascii=False)}\n```"
        )
        assert _parse_llm_json_response(attr_response) == scalar_embedded

    # Parity desync recovery: earlier unclosed fences or multiline same-line
    # JSON examples must not cause the genuine line-level ```json answer block
    # to lose to an incidental inline ```json snippet or the earlier example.
    assert _parse_llm_json_response(
        'Code:\n```python\nx = 1\n```json\n{"answer": 1}\n```\nAlso e.g. ```json [5] ``` ok'
    ) == {"answer": 1}
    assert _parse_llm_json_response(
        '```\n```json\n{"answer": 1}\n```\nNote: format is ```json [5] ```'
    ) == {"answer": 1}
    assert _parse_llm_json_response(
        'Format:\n```json {"summary": "ex",\n "x": 1}\n```\nAnswer:\n```json\n{"summary": "real"}\n```'
    ) == {"summary": "real"}
    assert _parse_llm_json_response(
        'Format:\n```json {"summary": "ex",\n "x": 1}\nAnswer:\n```json\n{"summary": "real"}\n```'
    ) == {"summary": "real"}
    assert _parse_llm_json_response(
        'Notes:\n```python\n```json\n123\n```\n```\nFinal: ```json {"summary": "ok"} ```'
    ) == {"summary": "ok"}

    # Linear-time regex guard: long trailing whitespace or backticks before
    # non-whitespace or bare CR on fence lines must not trigger quadratic
    # regex backtracking.
    for adversarial in (
        f'x\n```json{" " * 40000}y\n```json\n{{"ok": 1}}\n```',
        f'x\n```{" " * 40000}x\n```json\n{{"ok": 1}}\n```',
        f'```{" " * 40000}x\n```json\n{{"ok": 1}}\n```',
        f'x\n```{" " * 20000}\rz\n```json\n{{"ok": 1}}\n```',
        f'x\n{"`" * 20000}\rz\n```json\n{{"ok": 1}}\n```',
    ):
        t0 = time.perf_counter()
        assert _parse_llm_json_response(adversarial) == {"ok": 1}
        assert (time.perf_counter() - t0) < 0.5


@pytest.mark.asyncio
async def test_review_history_preserves_additional_kwargs_on_ordinary_messages_and_drops_length_on_edit(
    tmp_path,
):
    mgr, name = _make_manager(tmp_path)
    snapshot = [
        HumanMessage(
            content="我在共享屏幕给你看报错",
            additional_kwargs={"memory_line_context": "screen_share"},
        ),
        AIMessage(
            content="我看到报错信息了，先检查配置",
            additional_kwargs={
                "dialog_source": "proactive",
                "anti_repeat_response_id": "resp-1",
                "anti_repeat_visible_text_length": "14",
            },
        ),
        AIMessage(
            content="原封不动保留的回复",
            additional_kwargs={
                "dialog_source": "proactive",
                "anti_repeat_response_id": "resp-2",
                "anti_repeat_visible_text_length": "9",
            },
        ),
        HumanMessage(
            content="旧消息甲",
            additional_kwargs={"memory_line_context": "screen_a"},
        ),
        HumanMessage(
            content="旧消息乙",
            additional_kwargs={"memory_line_context": "screen_b"},
        ),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)

    class _OrdinaryKwargsReviewLLM:
        async def ainvoke(self, _prompt: str, **_kwargs: Any):
            payload = {
                "explanation": "polish first two rows, keep third verbatim, synthesize one unattributed human row",
                "corrected_dialogue": [
                    {"source_index": 0, "role": "Alex", "content": "我在共享屏幕给你看这个报错"},
                    {"source_index": 1, "role": name, "content": "看到报错了，先查配置"},
                    {"source_index": 2, "role": name, "content": "原封不动保留的回复"},
                    # Two unmatched human snapshot rows (3 & 4) remain with distinct additional_kwargs,
                    # so _resolve_review_sources genuinely resolves this row to source=None.
                    {"role": "Alex", "content": "补充一句全新总结"},
                ],
            }
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    mgr._get_review_llm = lambda *_a, **_kw: _OrdinaryKwargsReviewLLM()
    status, _fp = await mgr.review_history(name, snapshot=list(snapshot))
    assert status == "patched"

    reloaded = _read_recent(mgr.log_file_path[name])
    assert len(reloaded) == 4
    # Row 0 (edited ordinary message): keeps memory_line_context.
    assert reloaded[0].content == "我在共享屏幕给你看这个报错"
    assert reloaded[0].additional_kwargs == {"memory_line_context": "screen_share"}
    # Row 1 (edited proactive AI message): keeps dialog_source & response_id, drops stale visible_text_length.
    assert reloaded[1].content == "看到报错了，先查配置"
    assert reloaded[1].additional_kwargs == {
        "dialog_source": "proactive",
        "anti_repeat_response_id": "resp-1",
    }
    # Row 2 (verbatim proactive AI message): keeps all additional_kwargs including visible_text_length.
    assert reloaded[2].content == "原封不动保留的回复"
    assert reloaded[2].additional_kwargs == {
        "dialog_source": "proactive",
        "anti_repeat_response_id": "resp-2",
        "anti_repeat_visible_text_length": "9",
    }
    # Row 3 (unattributed message): does not inherit additional_kwargs from any snapshot row.
    assert reloaded[3].content == "补充一句全新总结"
    assert reloaded[3].additional_kwargs == {}


def test_truncate_to_tokens_and_head_tail_preserve_utf8_boundaries():
    # 1. truncate_to_tokens never leaks trailing U+FFFD on CJK/emoji cuts.
    prefix_text = "😀🎉🔥🚀中文开头一二三四五六七八九十后续内容"
    for budget in range(1, 25):
        out = truncate_to_tokens(prefix_text, budget)
        assert "\ufffd" not in out, f"truncate_to_tokens budget={budget} leaked U+FFFD: {out!r}"
        assert prefix_text.startswith(out), f"budget={budget} broke prefix invariant: {out!r}"
        assert count_tokens(out) <= budget

    # Earlier genuine U+FFFD in the dropped suffix must not stop trimming split prefix cuts.
    with_trailing_ufffd = prefix_text + "尾部真实异常\ufffd结束"
    for budget in range(1, 20):
        out = truncate_to_tokens(with_trailing_ufffd, budget)
        assert with_trailing_ufffd.startswith(out)
        assert count_tokens(out) <= budget
        if len(out) <= len(prefix_text):
            assert "\ufffd" not in out

    # Genuine U+FFFD inside the retained prefix is kept intact.
    kept_head = "保留前缀里的\ufffd真实字符"
    with_kept_ufffd = kept_head + "很长的后续尾巴一二三四五六七八九十" * 10
    head_budget = count_tokens(kept_head) + 4
    out_kept = truncate_to_tokens(with_kept_ufffd, head_budget)
    assert with_kept_ufffd.startswith(out_kept)
    assert kept_head in out_kept
    assert "\ufffd" in out_kept
    assert count_tokens(out_kept) <= head_budget

    # 2. truncate_head_tail_tokens repairs both ends cleanly without leaking U+FFFD.
    sep = "…[省略中段]…"
    long_cjk_emoji = (
        "开头😀🎉🔥🚀中文内容一二三四五六七八九十"
        + "中段真实替换符\ufffd忽略区域" * 6
        + "结尾中文内容一二三四五六七八九十😀🎉🔥🚀"
    )
    sep_tokens = count_tokens(sep)
    for half in range(4, 24):
        out = truncate_head_tail_tokens(long_cjk_emoji, half, half, separator=sep)
        assert count_tokens(out) <= half * 2
        if half * 2 <= sep_tokens:
            assert "\ufffd" not in out
            assert long_cjk_emoji.startswith(out)
        else:
            assert sep in out
            head_part, tail_part = out.split(sep, 1)
            assert "\ufffd" not in head_part, f"half={half} head leaked U+FFFD: {head_part!r}"
            assert "\ufffd" not in tail_part, f"half={half} tail leaked U+FFFD: {tail_part!r}"
            assert long_cjk_emoji.startswith(head_part)
            assert long_cjk_emoji.endswith(tail_part)

    # Genuine U+FFFD inside both retained head and retained tail stays intact.
    head_genuine = "开头真实\ufffd标记"
    tail_genuine = "结尾真实\ufffd标记"
    both_genuine = head_genuine + ("中段填充汉字内容" * 40) + tail_genuine
    half_cap = max(count_tokens(head_genuine), count_tokens(tail_genuine)) + count_tokens(sep) + 4
    out_both = truncate_head_tail_tokens(both_genuine, half_cap, half_cap, separator=sep)
    head_part, tail_part = out_both.split(sep, 1)
    assert head_genuine in head_part
    assert tail_genuine in tail_part
    assert both_genuine.startswith(head_part)
    assert both_genuine.endswith(tail_part)

    # Tiny head/tail budgets that trim both multi-byte ends to empty must
    # degrade cleanly (prefix truncation or separator) instead of returning "".
    tiny_emoji = "😀😀😀😀😀"
    out_tiny = truncate_head_tail_tokens(tiny_emoji, 2, 1, separator=".")
    assert out_tiny != ""
    assert "\ufffd" not in out_tiny
    assert count_tokens(out_tiny) <= 3


def test_commit_review_restored_truncated_log_counts_only_retained_slice(tmp_path):
    mgr, name = _make_manager(tmp_path)
    snapshot = [
        HumanMessage(content="oversized-0 " * 50),
        AIMessage(content="a1"),
        HumanMessage(content="u2"),
    ]
    _write_recent(mgr.log_file_path[name], snapshot)
    file_path = mgr.log_file_path[name]

    # Case 1: Model returns 4 messages for capacity=3 so source_index 0 is dropped
    # by retained[-take_count:]; restored_truncated must NOT be logged.
    corrected_overflow = [
        HumanMessage(content="preview-0"),
        AIMessage(content="a1"),
        HumanMessage(content="u2"),
        AIMessage(content="a3"),
    ]
    status, _fp, detail = mgr._commit_review_locked(
        file_path,
        name,
        list(snapshot),
        corrected_overflow,
        source_indexes=[0, 1, 2, None],
        truncated_source_indexes={0},
    )
    assert status == "patched"
    assert "restored_truncated=" not in detail

    # Case 2: Source 0 IS inside retained[-take_count:]; restored_truncated=1 is logged.
    _write_recent(file_path, snapshot)
    corrected_kept = [
        HumanMessage(content="preview-0"),
        AIMessage(content="a1"),
        HumanMessage(content="u2"),
    ]
    status2, _fp2, detail2 = mgr._commit_review_locked(
        file_path,
        name,
        list(snapshot),
        corrected_kept,
        source_indexes=[0, 1, 2],
        truncated_source_indexes={0},
    )
    assert status2 == "patched"
    assert "restored_truncated=1" in detail2


# ── 7. Eight-locale compression prompt guardrails ───────────────────────────


_NO_FABRICATION_TOKENS = {
    "zh": ("不要脑补未提及的细节或结论", "不要随意泛化改写"),
    "zh-TW": ("不要臆測或腦補未提及的細節或結論", "不要隨意泛化改寫"),
    "en": ("do not invent unmentioned details or conclusions", "without over-generalizing"),
    "ja": ("推測で補わないでください", "安易に一般化せず原意を保って"),
    "ko": ("지어내지 마세요", "일반화하지 말고 원뜻을 유지"),
    "ru": ("не додумывая деталей и выводов", "без обобщения"),
    "es": ("no inventes detalles ni conclusiones", "sin generalizar"),
    "pt": ("não invente detalhes nem conclusões", "sem generalizar"),
}


@pytest.mark.parametrize(
    "table_name",
    [
        "RECENT_HISTORY_MANAGER_PROMPT",
        "DETAILED_RECENT_HISTORY_MANAGER_PROMPT",
        "FURTHER_SUMMARIZE_PROMPT",
    ],
)
@pytest.mark.parametrize("lang", LANGS)
def test_compression_prompts_have_anti_fabrication_and_verbatim_guardrails(table_name: str, lang: str):
    table = getattr(prompts, table_name)
    text = table[lang]
    no_fab, keep_exact = _NO_FABRICATION_TOKENS[lang]
    assert no_fab in text
    assert keep_exact in text
    assert text.count("%s") == 1 and text.replace("%s", "").count("%") == 0
