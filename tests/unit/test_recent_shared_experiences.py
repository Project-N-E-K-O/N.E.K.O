# -*- coding: utf-8 -*-
"""Shared experiences riding the recent-history compression (memory/recent.py).

The summary answer may carry one optional key. Whatever is in it, the summary
itself is kept or rejected exactly as before; the cards are written only once
the memo has been committed, on either commit path.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory import experiences
from memory import recent as recent_module
from memory.experiences import ExperienceStore
from memory.recent import CompressedRecentHistoryManager, CompressionResult
from utils.llm_client import AIMessage, HumanMessage, SystemMessage, messages_from_dict, messages_to_dict

NAME = "Xiaoba"
CARD = {"action": "create", "kind": "video", "title": "Dune", "status": "ongoing",
        "progress": "part one", "summary": "They watched the first half.", "user_reaction": "Master loved the score."}


class _FakeConfig:
    def __init__(self, recent_path: str):
        self._recent_path = recent_path

    async def aget_character_data(self):
        return (None, None, None, None, {}, None, None, None, {NAME: self._recent_path})


class _ScriptedLLM:
    """Answers each call with the next scripted body and records the prompts."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def ainvoke(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return SimpleNamespace(content=answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False))

    async def aclose(self):
        return None


@pytest.fixture(autouse=True)
def _writable(monkeypatch):
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)


def _make(tmp_path: Path, answers, *, with_store: bool = True):
    recent_path = str(tmp_path / NAME / "recent.json")
    (tmp_path / NAME).mkdir(parents=True, exist_ok=True)
    manager = object.__new__(CompressedRecentHistoryManager)
    manager._config_manager = _FakeConfig(recent_path)
    manager.max_history_length = 4
    manager.compress_threshold = 5
    manager.log_file_path = {NAME: recent_path}
    manager.name_mapping = {"human": "Master", "ai": NAME, "system": "SYSTEM_MESSAGE"}
    manager.user_histories = {NAME: []}
    llm = _ScriptedLLM(answers)
    manager._get_llm = lambda: llm
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path))) if with_store else None
    if with_store:
        manager.experience_store = store
    return manager, llm, store, recent_path


def _conversation(pairs: int = 4) -> list:
    messages = []
    for index in range(pairs):
        messages.append(HumanMessage(content=f"We are watching Dune, minute {index}."))
        messages.append(AIMessage(content=f"[20261202 Wed 20:{10 + index:02d}] It looks great."))
    return messages


def _write_recent(path: str, messages: list) -> None:
    Path(path).write_text(json.dumps(messages_to_dict(messages), ensure_ascii=False), encoding="utf-8")


def _read_recent(path: str) -> list:
    return messages_from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


# ── the optional key ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_summary_may_carry_shared_experiences(tmp_path):
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "Right now: watching Dune.", "experiences": [CARD]}])
    result = await manager.compress_history(_conversation(), NAME)

    memo, summary = result          # still the pair every caller unpacks
    assert isinstance(result, CompressionResult) and isinstance(memo, SystemMessage)
    assert summary == "Right now: watching Dune." and summary in memo.content
    assert [op["title"] for op in result.experience_ops] == ["Dune"]
    assert len(llm.prompts) == 1
    assert "shared-experience catalog" in llm.prompts[0] and "(nothing recorded yet)" in llm.prompts[0]
    assert "{CATALOG}" not in llm.prompts[0] and "{LANLAN_NAME}" not in llm.prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [
    "a show called Dune", 7, None, {"title": "Dune"}, [1, 2, 3], [{"action": "remember", "title": "Dune"}], [],
])
async def test_a_malformed_key_costs_the_cards_and_never_the_summary(tmp_path, value):
    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "Right now: watching Dune.", "experiences": value}])
    result = await manager.compress_history(_conversation(), NAME)
    assert result[1] == "Right now: watching Dune." and result.experience_ops == []


@pytest.mark.asyncio
async def test_an_answer_without_summary_is_still_a_failure(tmp_path):
    """The optional key adds no fallback: no summary key, no compression, however good the rest looks."""
    manager, llm, _store, _ = _make(tmp_path, [{"experiences": [CARD]}])
    assert await manager.compress_history(_conversation(), NAME) is None
    assert len(llm.prompts) == 3


@pytest.mark.asyncio
async def test_a_span_nobody_but_the_character_spoke_in_asks_for_nothing(tmp_path):
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "She talked to herself.", "experiences": [CARD]}])
    monologue = [AIMessage(content=f"[20261202 Wed 20:1{i}] anyone there?") for i in range(6)]
    result = await manager.compress_history(monologue, NAME)
    assert "shared-experience catalog" not in llm.prompts[0]
    assert result[1] == "She talked to herself." and result.experience_ops == []


@pytest.mark.asyncio
async def test_without_a_store_the_prompt_and_the_call_are_as_before(tmp_path):
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "plain", "experiences": [CARD]}], with_store=False)
    calls = []
    original = manager._invoke_summary_llm

    async def plain_only(prompt):               # a stub with the old signature must keep working
        calls.append(prompt)
        return await original(prompt)

    manager._invoke_summary_llm = plain_only
    result = await manager.compress_history(_conversation(), NAME)
    assert len(calls) == 1 and "shared-experience catalog" not in calls[0]
    assert result[1] == "plain" and result.experience_ops == []


@pytest.mark.asyncio
async def test_the_catalog_lists_cards_that_can_be_updated(tmp_path):
    manager, llm, store, _ = _make(tmp_path, [{"summary": "ok"}])
    _, card_id = store.upsert_keyed(NAME, "watch:job-1", kind="video", source="watch_together",
                                    title="Arrival", status="ongoing", progress="watched to 10:00")
    await manager.compress_history(_conversation(), NAME)
    assert f"[{card_id}] video/ongoing | Arrival | watched to 10:00" in llm.prompts[0]
    assert "(nothing recorded yet)" not in llm.prompts[0]


# ── which answer the cards come from ───────────────────────────────────


@pytest.mark.asyncio
async def test_cards_come_from_the_answer_that_is_adopted(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_module, "MAX_SUMMARY_TOKENS", 20)
    too_long = "word " * 200
    discarded = {**CARD, "title": "Discarded"}
    manager, llm, _store, _ = _make(tmp_path, [
        {"summary": too_long, "experiences": [discarded]},
        {"summary": "short one", "experiences": [CARD]},
    ])
    manager.further_compress = AsyncMock(return_value=None)     # the second pass fails: stage one runs again
    result = await manager.compress_history(_conversation(), NAME)
    assert result[1] == "short one" and [op["title"] for op in result.experience_ops] == ["Dune"]
    assert len(llm.prompts) == 2


@pytest.mark.asyncio
async def test_a_second_pass_keeps_the_cards_of_the_answer_it_shortened(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_module, "MAX_SUMMARY_TOKENS", 20)
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "word " * 200, "experiences": [CARD]}])
    manager.further_compress = AsyncMock(return_value="shortened")
    result = await manager.compress_history(_conversation(), NAME)
    assert result[1] == "shortened" and [op["title"] for op in result.experience_ops] == ["Dune"]
    # The second pass is a different prompt and is never asked for experiences.
    manager.further_compress.assert_awaited_once()
    assert len(llm.prompts) == 1


@pytest.mark.asyncio
async def test_segments_are_never_asked_for_experiences(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 60)
    segment_card = {**CARD, "title": "From a segment"}
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "unused"}])

    async def answer(prompt, **_kwargs):
        # A segment that volunteers experiences anyway must be ignored.
        llm.prompts.append(prompt)
        final = "shared-experience catalog" in prompt
        body = {"summary": "whole" if final else "part", "experiences": [CARD if final else segment_card]}
        return SimpleNamespace(content=json.dumps(body))

    llm.ainvoke = answer
    result = await manager.compress_history(_conversation(pairs=4), NAME)
    assert len(llm.prompts) >= 3, "the input was meant to be split"
    assert all("shared-experience catalog" not in prompt for prompt in llm.prompts[:-1])
    assert "shared-experience catalog" in llm.prompts[-1]
    assert [op["title"] for op in result.experience_ops] == ["Dune"]


# ── the memo fed back in ───────────────────────────────────────────────


def test_the_memo_is_fed_back_whole_while_a_long_message_is_still_cut(tmp_path):
    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "x"}])
    middle = "MIDDLE-PARAGRAPH-MARKER"
    body = ("Right now: " + "alpha " * 300) + middle + (" beta" * 300)
    memo = SystemMessage(content="Memo from prior conversations: " + body)
    long_message = HumanMessage(content=("alpha " * 300) + middle + (" beta" * 300))
    rendered = manager._render_messages_to_text([memo, long_message], NAME)
    memo_line, message_line = rendered.split("\nMaster | ", 1)
    assert middle in memo_line, "a memo longer than one message's budget lost its middle"
    assert middle not in message_line


def test_only_the_memo_gets_the_larger_budget(tmp_path, monkeypatch):
    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "x"}])
    monkeypatch.setattr(recent_module, "RECENT_MEMO_INPUT_MAX_TOKENS", 30)
    memo = SystemMessage(content="Memo from prior conversations: " + "gamma " * 400)
    archive_note = SystemMessage(content="Game Module Postgame Record: " + "gamma " * 400 + "TAIL-MARKER")
    assert len(manager._render_message_content(memo)) < 400
    assert "TAIL-MARKER" in manager._render_message_content(archive_note)   # head and tail, as before


# ── commit: the foreground splice ──────────────────────────────────────


@pytest.mark.asyncio
async def test_a_committed_compression_writes_its_cards(tmp_path):
    manager, _llm, store, recent_path = _make(tmp_path, [{"summary": "Right now: watching Dune.", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    done = AsyncMock()
    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done)

    history = _read_recent(recent_path)
    assert isinstance(history[0], SystemMessage) and "watching Dune" in history[0].content
    [card] = store.load_cards(NAME)
    assert card["title"] == "Dune" and card["source"] == "recent_compress"
    # Dated by the replies in the compressed span, not by the moment of compression.
    assert card["event_start_at"] == "2026-12-02T20:10:00" and card["event_time_approximate"] is False
    assert done.await_args.args[2] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["moot", "failed"])
async def test_a_compression_that_did_not_land_writes_nothing(tmp_path, status):
    manager, _llm, store, recent_path = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    manager._splice_compressed_locked = MagicMock(return_value=status)
    await manager.update_history([HumanMessage(content="still here")], NAME)
    assert store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_a_preempted_compression_writes_nothing(tmp_path):
    manager, llm, store, recent_path = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    preempted = asyncio.get_running_loop().create_future()
    preempted.set_result(None)
    done = AsyncMock()
    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done, preempted=preempted)
    assert llm.prompts == [] and store.load_cards(NAME) == []
    assert done.await_args.args[2] is False        # handed to the background path instead
    assert not isinstance(_read_recent(recent_path)[0], SystemMessage)


@pytest.mark.asyncio
async def test_replaying_a_commit_makes_no_second_card(tmp_path):
    manager, _llm, store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    await manager.acommit_compression_experiences(NAME, snapshot, compressed)
    await manager.acommit_compression_experiences(NAME, snapshot, compressed)
    assert len(store.load_cards(NAME)) == 1


@pytest.mark.asyncio
async def test_a_failing_store_never_fails_the_commit(tmp_path):
    manager, _llm, store, recent_path = _make(tmp_path, [{"summary": "kept", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    store.aapply_compression = AsyncMock(side_effect=OSError("disk full"))
    await manager.update_history([HumanMessage(content="still here")], NAME)
    assert "kept" in _read_recent(recent_path)[0].content


@pytest.mark.asyncio
async def test_theater_capsules_are_not_part_of_the_span(tmp_path):
    manager, _llm, store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    capsule = AIMessage(content="[20200101 Wed 00:00] a capsule",
                        metadata={"source": "theater_numeric_v2", "story_id": "s", "session_id": "1"})
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    await manager.acommit_compression_experiences(NAME, [capsule, *snapshot], compressed)
    await manager.acommit_compression_experiences(NAME, snapshot, compressed)        # same span without it
    [card] = store.load_cards(NAME)
    assert card["event_start_at"].startswith("2026-12-02")


# ── commit: the background path ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("status,written", [("merged", True), ("moot", False), ("failed", False)])
async def test_the_background_path_writes_cards_only_when_its_memo_merged(status, written):
    from app import memory_server

    snapshot = _conversation()
    result = CompressionResult(SystemMessage(content="memo"), "s", [dict(CARD)])
    manager = MagicMock()
    manager.compress_history = AsyncMock(return_value=result)
    manager.merge_backup_memo = AsyncMock(return_value=status)
    manager.acommit_compression_experiences = AsyncMock()
    manager.enforce_hard_cap = AsyncMock()
    review = memory_server.review
    with patch.object(memory_server.runtime, "recent_history_manager", manager), \
            patch.object(review, "_record_compress_backup_failure", AsyncMock(return_value=1)), \
            patch.object(review, "_clear_compress_backup_failure", AsyncMock()), \
            patch("app.memory_server.long_term_sync.queue_capture", MagicMock()):
        await review._run_backup_compress(NAME, snapshot, False)

    if written:
        manager.acommit_compression_experiences.assert_awaited_once_with(NAME, snapshot, result)
    else:
        manager.acommit_compression_experiences.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_background_path_skips_a_character_released_meanwhile():
    from app import memory_server

    result = CompressionResult(SystemMessage(content="memo"), "s", [dict(CARD)])
    manager = MagicMock()
    manager.compress_history = AsyncMock(return_value=result)
    manager.merge_backup_memo = AsyncMock(return_value="merged")
    manager.acommit_compression_experiences = AsyncMock()
    review = memory_server.review
    # Current for the merge, released by the time the cards would be written.
    current = iter([True, False])
    with patch.object(memory_server.runtime, "recent_history_manager", manager), \
            patch.object(review, "_generation_is_current", lambda _generation: next(current, False)), \
            patch.object(review, "_clear_compress_backup_failure", AsyncMock()), \
            patch("app.memory_server.long_term_sync.queue_capture", MagicMock()):
        await review._run_backup_compress(NAME, _conversation(), False)
    manager.acommit_compression_experiences.assert_not_awaited()
