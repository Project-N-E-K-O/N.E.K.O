# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from memory.recent import CompressedRecentHistoryManager
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    messages_from_dict,
    messages_to_dict,
)


class _InvalidSummaryLLM:
    """Return unparseable content to simulate repeated summary-model failures."""

    def __init__(self):
        self.calls = 0

    async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
        self.calls += 1

        class _R:
            content = "not-json"

        return _R()

    async def aclose(self) -> None:
        return None


class _FakeConfig:
    """Provide only the character recent-history path required by update_history."""

    def __init__(self, character_name: str, recent_path: str):
        self._character_name = character_name
        self._recent_path = recent_path

    async def aget_character_data(self):
        return (
            None,
            None,
            None,
            None,
            {},
            None,
            None,
            None,
            {self._character_name: self._recent_path},
        )


class _FakeModelConfig:
    """Serves the official DeepSeek V4 endpoint and records which feature asked."""

    def __init__(self):
        self.features: list[str] = []

    def get_model_api_config(self, feature: str) -> dict[str, Any]:
        self.features.append(feature)
        return {
            "model": "deepseek-v4-pro",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "test-key",
            "provider_type": None,
            "api_protocol": "deepseek",
        }


@pytest.fixture(autouse=True)
def _patch_cloudsave(monkeypatch):
    monkeypatch.setattr(
        "memory.recent.assert_cloudsave_writable",
        lambda *a, **kw: None,
    )


def _run(coro):
    return asyncio.run(coro)


def _make_manager(
    tmp_path: Path,
    character_name: str = "Xiaoba",
) -> tuple[CompressedRecentHistoryManager, str]:
    recent_path = str(tmp_path / "recent.json")
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = _FakeConfig(character_name, recent_path)
    mgr.max_history_length = 4
    mgr.compress_threshold = 5
    mgr.log_file_path = {character_name: recent_path}
    mgr.name_mapping = {
        "human": "Master",
        "ai": character_name,
        "system": "SYSTEM_MESSAGE",
    }
    mgr.user_histories = {character_name: []}
    return mgr, character_name


def _write_recent(path: str, messages: list) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(messages_to_dict(messages), f, ensure_ascii=False)


def _read_recent(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        return messages_from_dict(json.load(f))


def test_compress_history_returns_none_when_summary_llm_keeps_failing(tmp_path):
    mgr, name = _make_manager(tmp_path)
    fake_llm = _InvalidSummaryLLM()
    setattr(mgr, "_get_llm", lambda: fake_llm)
    setattr(
        mgr,
        "_aread_last_past_block_update_at",
        lambda _name: asyncio.sleep(0, result=None),
    )

    result = _run(mgr.compress_history([HumanMessage(content="hello")], name))

    assert result is None
    assert fake_llm.calls == 3


def test_deepseek_thinking_is_disabled_only_for_memory_compression():
    """Compression must run thinking-off; review keeps thinking on at low effort.

    Deliberately goes through the real ``create_chat_llm`` instead of stubbing it:
    thinking-off is resolved by the factory from the model name, so a stub would
    only show what ``_get_llm`` passed (nothing) and prove nothing about what the
    client ends up sending.
    """
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = _FakeModelConfig()

    compression = mgr._get_llm()
    review = mgr._get_review_llm()

    assert mgr._config_manager.features == ["memory", "memory"]
    assert compression.extra_body == {"thinking": {"type": "disabled"}}
    # Memory organization overrides the factory's thinking-disabled parser, keeping thinking enabled. DeepSeek's
    # native thinking can exceed output limits (now enforced after max_tokens fix), so explicitly set low effort.
    assert review.extra_body == {"reasoning_effort": "low"}


def test_update_history_preserves_existing_memo_when_compression_fails(tmp_path):
    mgr, name = _make_manager(tmp_path)
    old_messages = [
        SystemMessage(content="先前对话的备忘录: 柚希喜欢咖啡，讨厌重复提醒。"),
        HumanMessage(content="old user 1"),
        AIMessage(content="old ai 1"),
        HumanMessage(content="old user 2"),
        AIMessage(content="old ai 2"),
        HumanMessage(content="old user 3"),
    ]
    _write_recent(mgr.log_file_path[name], old_messages)
    compress_calls = 0

    async def _failed_compress(*args, **kwargs):
        nonlocal compress_calls
        compress_calls += 1
        return None

    setattr(mgr, "compress_history", _failed_compress)

    _run(
        mgr.update_history(
            [AIMessage(content="new ai")],
            name,
            compress=True,
            on_compress_done=_background_compress_callback(mgr),
        )
    )

    assert compress_calls == 1
    final = _read_recent(mgr.log_file_path[name])
    assert len(final) == len(old_messages) + 1
    assert isinstance(final[0], SystemMessage)
    assert final[0].content == old_messages[0].content
    assert final[-1].content == "new ai"


# ── Regressions: persistent-failure fallback / segmented compression / background merge ──

class _ValidSummaryLLM:
    """Return a valid JSON summary to simulate successful compression."""

    def __init__(self, summary: str = "压缩后的摘要"):
        self.calls = 0
        self._summary = summary

    async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
        self.calls += 1
        payload = json.dumps({"summary": self._summary}, ensure_ascii=False)

        class _R:
            content = payload

        return _R()

    async def aclose(self) -> None:
        return None


def _mock_summary_anchors(mgr):
    """Mock past-block anchor reads/writes so successful compress_history never touches on-disk metadata."""
    setattr(mgr, "_aread_last_past_block_update_at", lambda _n: asyncio.sleep(0, result=None))
    setattr(mgr, "_awrite_last_past_block_update_at", lambda _n: asyncio.sleep(0, result=None))


def test_compress_history_returns_memo_on_success(tmp_path):
    mgr, name = _make_manager(tmp_path)
    fake_llm = _ValidSummaryLLM("柚希今天聊了咖啡。")
    setattr(mgr, "_get_llm", lambda: fake_llm)
    _mock_summary_anchors(mgr)

    result = _run(mgr.compress_history([HumanMessage(content="hello")], name))

    assert result is not None
    memo, summary = result
    assert isinstance(memo, SystemMessage)
    assert "柚希今天聊了咖啡。" in summary
    assert fake_llm.calls == 1  # Small input takes the single-call path without segmentation.


def test_split_messages_by_budget(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr("memory.recent.RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 5)
    msgs = [HumanMessage(content=f"message number {i}") for i in range(6)]
    chunks = mgr._split_messages_by_budget(msgs, name)
    assert len(chunks) >= 2
    assert sum(len(c) for c in chunks) == len(msgs)  # No messages lost.
    flat = [m for c in chunks for m in c]
    assert [m.content for m in flat] == [m.content for m in msgs]  # Order preserved.


def test_render_without_theater_skips_locale_pass_and_matches_legacy(tmp_path, monkeypatch):
    """Ordinary batches must not pay for theater locale detection and must
    render byte-identically to the pre-theater implementation."""
    mgr, name = _make_manager(tmp_path)
    msgs = [
        HumanMessage(content="早上好，今天想吃草莓蛋糕" * 40),
        AIMessage(content="好呀，我也想吃~"),
        SystemMessage(content="system note"),
    ]

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("locale pass must not run without theater messages")

    monkeypatch.setattr(mgr, "_summary_prompt_locale_text", _forbidden)

    name_mapping = mgr.name_mapping.copy()
    name_mapping["ai"] = name
    legacy = "\n".join(
        f"{name_mapping.get(m.type, m.type)} | {mgr._render_message_content(m)}"
        for m in msgs
    )
    assert mgr._render_messages_to_text(msgs, name) == legacy
    assert mgr._split_messages_by_budget(msgs, name) == [msgs]


def test_compress_history_uses_segmented_path_for_large_input(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr("memory.recent.RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 5)
    fake_llm = _ValidSummaryLLM("s")
    setattr(mgr, "_get_llm", lambda: fake_llm)
    _mock_summary_anchors(mgr)

    msgs = [HumanMessage(content=f"message number {i}") for i in range(6)]
    result = _run(mgr.compress_history(msgs, name))

    assert result is not None
    assert fake_llm.calls > 1  # Segmentation occurred (multiple map calls + final main summary).


def test_enforce_hard_cap_drops_oldest_keeps_memo_and_recent(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)
    memo = SystemMessage(content="先前对话的备忘录: 长期记忆。")
    body = [HumanMessage(content=f"original message {i} with some length") for i in range(12)]
    _write_recent(mgr.log_file_path[name], [memo] + body)

    _run(mgr.enforce_hard_cap(name))

    kept = mgr.user_histories[name]
    assert isinstance(kept[0], SystemMessage)  # Preserve the memo (compressed long-term memory).
    assert kept[0].content == memo.content
    assert len(kept) < 1 + len(body)  # Oldest raw text removed.
    assert len(kept) >= 1 + mgr.max_history_length  # Preserve at least the latest max_history_length entries.
    assert kept[-1].content == body[-1].content  # Preserved entries are the newest.


def test_enforce_hard_cap_noop_when_under_budget(tmp_path):
    mgr, name = _make_manager(tmp_path)
    history = [SystemMessage(content="memo")] + [HumanMessage(content=f"m{i}") for i in range(8)]
    _write_recent(mgr.log_file_path[name], history)
    _run(mgr.enforce_hard_cap(name))
    assert mgr.user_histories[name] == history  # Below the large limit: leave unchanged.


def test_merge_backup_memo_merges_when_batch_present(tmp_path):
    mgr, name = _make_manager(tmp_path)
    batch = [
        HumanMessage(content="u1"), AIMessage(content="a1"),
        HumanMessage(content="u2"), AIMessage(content="a2"),
    ]
    new_during = [HumanMessage(content="during1"), AIMessage(content="during2")]
    _write_recent(mgr.log_file_path[name], list(batch) + list(new_during))
    memo = SystemMessage(content="先前对话的备忘录: 压缩结果。")

    status = _run(mgr.merge_backup_memo(name, list(batch), memo))

    assert status == "merged"
    merged = mgr.user_histories[name]
    assert merged[0] is memo
    assert [m.content for m in merged[1:]] == [m.content for m in new_during]  # Preserve entries added meanwhile.


def test_merge_backup_memo_moot_when_batch_gone(tmp_path):
    mgr, name = _make_manager(tmp_path)
    batch = [HumanMessage(content="u1"), AIMessage(content="a1"), HumanMessage(content="u2")]
    # Main path already compressed current to memo + recent; batch is no longer at its head.
    current = [SystemMessage(content="已压缩"), HumanMessage(content="recent")]
    _write_recent(mgr.log_file_path[name], current)

    status = _run(mgr.merge_backup_memo(name, list(batch), SystemMessage(content="memo")))

    assert status == "moot"
    assert mgr.user_histories[name][0].content == "已压缩"  # Leave current unchanged.


def test_update_history_always_defers_summary_to_callback(tmp_path):
    """update_history never invokes compress_history synchronously; it always hands off to on_compress_done."""
    mgr, name = _make_manager(tmp_path)
    msgs = [HumanMessage(content=f"m{i}") for i in range(7)]
    _write_recent(mgr.log_file_path[name], msgs)

    compress_called = []

    async def _should_not_run(*a, **k):
        compress_called.append(True)
        return (SystemMessage(content="memo"), "memo")

    setattr(mgr, "compress_history", _should_not_run)

    calls = []

    async def _cb(ln, snap, ok, detailed, admission_generation):
        calls.append((ln, len(snap), ok, detailed))

    _run(mgr.update_history([HumanMessage(content="new")], name, on_compress_done=_cb))
    assert compress_called == []
    assert calls == [(name, 5, False, False)]


def test_update_history_missing_callback_respects_defer_summary_contract(tmp_path, monkeypatch):
    """Over-threshold update_history without on_compress_done warns and raises only when defer_summary=True."""
    from memory import recent as recent_mod
    from memory.recent import RecentSummaryPendingError

    mgr, name = _make_manager(tmp_path)
    _write_recent(mgr.log_file_path[name], [HumanMessage(content=f"m{i}") for i in range(7)])
    warnings = []
    monkeypatch.setattr(recent_mod.logger, "warning", lambda msg, *a, **kw: warnings.append(str(msg)))

    _run(mgr.update_history([HumanMessage(content="no-defer")], name, compress=True, defer_summary=False))
    assert len(warnings) == 1
    assert "on_compress_done" in warnings[0]

    with pytest.raises(RecentSummaryPendingError) as exc_info:
        _run(mgr.update_history([HumanMessage(content="strict-defer")], name, compress=True, defer_summary=True))
    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert len(warnings) == 2


def _background_compress_callback(mgr, callback_calls: list | None = None):
    """Drive production review._compress_backup_snapshot from update_history's callback."""
    from contextlib import ExitStack
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.memory_server import gates, long_term_sync, review, runtime

    async def _cb(ln, snapshot, ok, detailed, admission_generation):
        assert ok is False
        if callback_calls is not None:
            callback_calls.append(list(snapshot))
        with ExitStack() as stack:
            stack.enter_context(patch.object(runtime, "recent_history_manager", mgr))
            stack.enter_context(patch.object(runtime, "_settle_locks", {}))
            stack.enter_context(patch.object(gates, "_maint_view", lambda _: {}))
            stack.enter_context(patch.object(review, "_clear_compress_backup_failure", AsyncMock()))
            stack.enter_context(patch.object(review, "_record_compress_backup_failure", AsyncMock(return_value=1)))
            stack.enter_context(patch.object(review, "_trim_failed_backup", AsyncMock()))
            stack.enter_context(patch.object(long_term_sync, "queue_capture", MagicMock()))
            stack.enter_context(patch.object(mgr, "acommit_compression_experiences", AsyncMock()))
            await review._compress_backup_snapshot(
                ln,
                snapshot,
                (detailed, "zh-CN"),
                admission_generation,
            )

    return _cb


def test_update_history_compresses_chat_without_swallowing_theater_episode(tmp_path):
    """Ordinary chat compression via production background snapshot preserves theater capsules."""

    mgr, name = _make_manager(tmp_path)
    theater_episode = SystemMessage(
        content="共同守住了雨夜里的住处。",
        metadata={
            "source": "theater_numeric_v2",
            "memory_tier": "episode_summary",
            "message_kind": "episode_summary",
            "story_id": "story_rain",
            "session_id": "session_rain_1",
            "story_title": "雨夜合租",
            "episode_status": "completed",
            "run_index": 1,
            "story_run_count": 1,
        },
    )
    original = [
        HumanMessage(content="m0"),
        theater_episode,
        AIMessage(content="m1"),
        HumanMessage(content="m2"),
        AIMessage(content="m3"),
        HumanMessage(content="m4"),
        AIMessage(content="m5"),
    ]
    _write_recent(mgr.log_file_path[name], original)
    compressed_inputs = _record_compress_inputs(mgr)
    _run(mgr.update_history(
        [HumanMessage(content="new")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr),
    ))

    final = _read_recent(mgr.log_file_path[name])
    preserved = [
        message
        for message in final
        if message.metadata.get("memory_tier") == "episode_summary"
    ]
    assert len(preserved) == 1
    assert preserved[0].metadata["session_id"] == "session_rain_1"
    assert len(compressed_inputs) == 1
    assert all(
        message.metadata.get("memory_tier") != "episode_summary"
        for message in compressed_inputs[0]
    )


def test_update_history_preserves_legacy_theater_message_before_migration(tmp_path):
    """Legacy theater records bypass ordinary summary models in production background snapshot."""

    mgr, name = _make_manager(tmp_path)
    legacy_theater = SystemMessage(
        content="旧版剧场记录。",
        metadata={
            "source": "theater_numeric_v2",
            "story_id": "legacy_story",
            "session_id": "legacy_session",
        },
    )
    original = [
        HumanMessage(content="m0"),
        legacy_theater,
        AIMessage(content="m1"),
        HumanMessage(content="m2"),
        AIMessage(content="m3"),
        HumanMessage(content="m4"),
        AIMessage(content="m5"),
    ]
    _write_recent(mgr.log_file_path[name], original)
    compressed_inputs = _record_compress_inputs(mgr)
    _run(mgr.update_history(
        [HumanMessage(content="new")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr),
    ))

    final = _read_recent(mgr.log_file_path[name])
    assert len(compressed_inputs) == 1
    assert all(message.metadata.get("source") != "theater_numeric_v2" for message in compressed_inputs[0])
    assert any(
        message.metadata.get("session_id") == "legacy_session"
        for message in final
    )


def test_hard_cap_treats_legacy_theater_messages_like_compression(tmp_path, monkeypatch):
    """The hard cap must keep legacy theater messages, and never pick one as memo head."""
    mgr, name = _make_manager(tmp_path)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 20)
    legacy_metadata = {
        "source": "theater_numeric_v2",
        "story_id": "legacy_story",
        "session_id": "legacy_session",
    }
    legacy_system = SystemMessage(content="legacy theater opening", metadata=legacy_metadata)
    legacy_ai = AIMessage(content="legacy theater performance", metadata=legacy_metadata)
    memo = SystemMessage(content="memo of earlier ordinary chat")
    body = [HumanMessage(content=f"original message {i} with some length") for i in range(12)]
    _write_recent(mgr.log_file_path[name], [legacy_system, memo, legacy_ai] + body)

    _run(mgr.enforce_hard_cap(name))

    kept = _read_recent(mgr.log_file_path[name])
    assert [message.content for message in kept[:3]] == [
        legacy_system.content, memo.content, legacy_ai.content,
    ]
    assert len(kept) < 3 + len(body)
    assert kept[-1].content == body[-1].content


def test_review_commit_preserves_capsule_position_between_ordinary_ranges(tmp_path):
    """Generic review crossing a theater capsule commit may modify only ordinary message slots."""  # noqa: DOCSTRING_CJK

    mgr, name = _make_manager(tmp_path)
    capsule = SystemMessage(
        content="剧场单集摘要。",
        metadata={
            "source": "theater_numeric_v2",
            "memory_tier": "episode_summary",
            "story_id": "story_review",
            "session_id": "session_review",
        },
    )
    current = [
        HumanMessage(content="旧问题"),
        AIMessage(content="旧回答"),
        capsule,
        HumanMessage(content="后续问题一"),
        AIMessage(content="后续回答一"),
        HumanMessage(content="后续问题二"),
        AIMessage(content="后续回答二"),
    ]
    snapshot = [message for message in current if message is not capsule]
    corrected = [
        HumanMessage(content="修正问题"),
        AIMessage(content="修正回答"),
        HumanMessage(content="修正后续一"),
        AIMessage(content="修正后续答一"),
        HumanMessage(content="修正后续二"),
        AIMessage(content="修正后续答二"),
    ]
    _write_recent(mgr.log_file_path[name], current)

    status, _fingerprint, _detail = mgr._commit_review_locked(
        mgr.log_file_path[name],
        name,
        snapshot,
        corrected,
    )

    final = _read_recent(mgr.log_file_path[name])
    assert status == "patched"
    assert final[2].metadata.get("session_id") == "session_review"
    assert [message.content for message in final if message is not final[2]] == [
        message.content for message in corrected
    ]


def test_merge_backup_memo_reports_failed_on_write_error(tmp_path, monkeypatch):
    mgr, name = _make_manager(tmp_path)
    batch = [HumanMessage(content="u1"), AIMessage(content="a1"), HumanMessage(content="u2")]
    _write_recent(mgr.log_file_path[name], batch)

    def _boom(*a, **k):
        raise OSError("disk full")

    # Persistence now funnels through utils.recent_file's locked write entry; move the patch point accordingly.
    monkeypatch.setattr("utils.recent_file.atomic_write_json", _boom)

    status = _run(mgr.merge_backup_memo(name, list(batch), SystemMessage(content="memo")))
    assert status == "failed"  # Persistence failure must report failed, never falsely claim merged.


def _theater_capsule(index: int) -> SystemMessage:
    return SystemMessage(
        content=f"剧场单集摘要 {index}",
        metadata={
            "source": "theater_numeric_v2",
            "memory_tier": "episode_summary",
            "message_kind": "episode_summary",
            "story_id": f"story_{index}",
            "session_id": f"session_{index}",
        },
    )


def _record_compress_inputs(mgr) -> list:
    calls: list[list] = []

    async def _ok(messages, *_args, **_kwargs):
        calls.append(list(messages))
        return (SystemMessage(content="普通聊天摘要"), "普通聊天摘要")

    setattr(mgr, "compress_history", _ok)
    return calls


def test_preserved_theater_capsules_do_not_count_toward_compress_threshold(tmp_path):
    """Preserved theater capsules must not re-trigger compression on every settle."""
    mgr, name = _make_manager(tmp_path)
    capsules = [_theater_capsule(index) for index in range(12)]
    original = [
        SystemMessage(content="先前对话的备忘录: 旧摘要"),
        *capsules,
        HumanMessage(content="h1"),
        AIMessage(content="a1"),
        HumanMessage(content="h2"),
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []

    # Ordinary messages: memo + 3 + 1 = 5, within threshold 5; twelve theater capsules must not push it over.
    _run(mgr.update_history(
        [AIMessage(content="a2")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr, bg_inputs),
    ))

    assert calls == []
    assert bg_inputs == []
    final = _read_recent(mgr.log_file_path[name])
    assert messages_to_dict(final) == messages_to_dict(
        original + [AIMessage(content="a2")]
    )


def test_compression_keeps_same_ordinary_tail_with_theater_capsules(tmp_path):
    """Over the ordinary threshold, the kept ordinary tail length is unchanged."""
    mgr, name = _make_manager(tmp_path)
    head_capsules = [_theater_capsule(index) for index in range(10)]
    middle_capsule = _theater_capsule(10)
    tail_capsule = _theater_capsule(11)
    original = [
        SystemMessage(content="先前对话的备忘录: 旧摘要"),
        *head_capsules,
        HumanMessage(content="h1"),
        AIMessage(content="a1"),
        HumanMessage(content="h2"),
        AIMessage(content="a2"),
        middle_capsule,
        HumanMessage(content="h3"),
        AIMessage(content="a3"),
        tail_capsule,
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []

    _run(mgr.update_history(
        [HumanMessage(content="h4")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr, bg_inputs),
    ))

    assert len(calls) == 1
    assert [message.content for message in calls[0]] == [
        "先前对话的备忘录: 旧摘要", "h1", "a1", "h2", "a2",
    ]
    final = _read_recent(mgr.log_file_path[name])
    ordinary = [
        message for message in final
        if message.metadata.get("source") != "theater_numeric_v2"
    ]
    assert [message.content for message in ordinary] == [
        "普通聊天摘要", "h3", "a3", "h4",
    ]
    assert len(ordinary) == mgr.max_history_length
    assert messages_to_dict(final) == messages_to_dict([
        SystemMessage(content="普通聊天摘要"),
        *head_capsules,
        middle_capsule,
        HumanMessage(content="h3"),
        AIMessage(content="a3"),
        tail_capsule,
        HumanMessage(content="h4"),
    ])


def test_compression_skips_summary_when_head_is_only_existing_memo(tmp_path):
    """Re-summarising a lone memo only erodes it, so no summary call is made."""
    mgr, name = _make_manager(tmp_path)
    mgr.max_history_length = 5
    mgr.compress_threshold = 4
    original = [
        SystemMessage(content="先前对话的备忘录: 旧摘要"),
        *[_theater_capsule(index) for index in range(3)],
        HumanMessage(content="h1"),
        AIMessage(content="a1"),
        HumanMessage(content="h2"),
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []

    _run(mgr.update_history(
        [AIMessage(content="a2")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr, bg_inputs),
    ))

    assert calls == []
    assert bg_inputs == []
    assert messages_to_dict(_read_recent(mgr.log_file_path[name])) == messages_to_dict(
        original + [AIMessage(content="a2")]
    )


@pytest.mark.parametrize(
    ("max_history_length", "compress_threshold", "head"),
    [
        # keep > threshold: the compressible head is just the existing memo.
        (5, 4, [SystemMessage(content="先前对话的备忘录: 旧摘要")]),
        # keep == 1: history[:-1+1] is history[:0], so only leading capsules.
        (1, 3, []),
    ],
)
def test_empty_or_memo_only_head_falls_back_to_hard_cap(
    tmp_path, max_history_length, compress_threshold, head,
):
    """Configs that make the guard reachable skip the summary and only hard-cap."""
    from unittest.mock import AsyncMock

    mgr, name = _make_manager(tmp_path)
    mgr.max_history_length = max_history_length
    mgr.compress_threshold = compress_threshold
    original = [
        *head,
        *[_theater_capsule(index) for index in range(2)],
        HumanMessage(content="h1"),
        AIMessage(content="a1"),
        HumanMessage(content="h2"),
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []
    hard_cap = AsyncMock()
    setattr(mgr, "enforce_hard_cap", hard_cap)

    _run(mgr.update_history(
        [AIMessage(content="a2")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr, bg_inputs),
    ))

    assert calls == []
    assert bg_inputs == []
    hard_cap.assert_awaited_once()
    assert hard_cap.await_args.args[0] == name


def test_repeated_idle_compression_with_capsules_summarises_once(tmp_path):
    """IdleMaint-style update_history([]) must not re-compress after one pass."""
    mgr, name = _make_manager(tmp_path)
    original = [
        SystemMessage(content="先前对话的备忘录: 旧摘要"),
        *[_theater_capsule(index) for index in range(12)],
        *[
            HumanMessage(content=f"h{index}") if index % 2 == 0
            else AIMessage(content=f"a{index}")
            for index in range(8)
        ],
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []

    for _ in range(3):
        _run(mgr.update_history(
            [],
            name,
            detailed=True,
            compress=True,
            on_compress_done=_background_compress_callback(mgr, bg_inputs),
        ))

    assert len(calls) == 1
    final = _read_recent(mgr.log_file_path[name])
    assert sum(
        1 for message in final
        if message.metadata.get("source") == "theater_numeric_v2"
    ) == 12


@pytest.mark.parametrize("max_history_length", [1, 2, 4])
def test_compression_slice_without_theater_matches_legacy_slice(
    tmp_path, max_history_length,
):
    """With no theater messages the compressed head is exactly the legacy slice."""
    mgr, name = _make_manager(tmp_path)
    mgr.max_history_length = max_history_length
    original = [
        HumanMessage(content=f"m{index}") if index % 2 == 0
        else AIMessage(content=f"m{index}")
        for index in range(8)
    ]
    _write_recent(mgr.log_file_path[name], original)
    calls = _record_compress_inputs(mgr)
    bg_inputs: list[list] = []

    _run(mgr.update_history(
        [HumanMessage(content="new")],
        name,
        compress=True,
        on_compress_done=_background_compress_callback(mgr, bg_inputs),
    ))

    history = original + [HumanMessage(content="new")]
    legacy_head = history[:-max_history_length + 1]
    assert [[message.content for message in call] for call in calls] == (
        [[message.content for message in legacy_head]] if legacy_head else []
    )
