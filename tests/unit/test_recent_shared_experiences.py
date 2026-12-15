# -*- coding: utf-8 -*-
"""Shared experiences riding the recent-history compression (memory/recent.py).

The summary answer may carry one optional key. Whatever is in it, the summary
itself is kept or rejected exactly as before; the cards are written only once
the memo has been committed, on either commit path.
"""
from __future__ import annotations

import asyncio
import json
import os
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


# ── commit: deferred handoff from update_history + background merge ────


@pytest.mark.asyncio
async def test_a_committed_compression_writes_its_cards(tmp_path):
    manager, _llm, store, recent_path = _make(tmp_path, [{"summary": "Right now: watching Dune.", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    callbacks = []

    async def done(name, snapshot, ok, detailed, generation):
        callbacks.append((name, ok))
        compressed = await manager.compress_history(snapshot, name, detailed)
        assert compressed is not None
        assert await manager.merge_backup_memo(
            name, snapshot, compressed[0], expected_generation=generation,
        ) == "merged"
        await manager.acommit_compression_experiences(name, snapshot, compressed, generation)

    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done)

    history = _read_recent(recent_path)
    assert isinstance(history[0], SystemMessage) and "watching Dune" in history[0].content
    [card] = store.load_cards(NAME)
    assert card["title"] == "Dune" and card["source"] == "recent_compress"
    # Dated by the replies in the compressed span, not by the moment of compression.
    assert card["event_start_at"] == "2026-12-02T20:10:00" and card["event_time_approximate"] is False
    assert callbacks == [(NAME, False)]


@pytest.mark.asyncio
async def test_update_history_defers_summary_and_writes_no_cards_synchronously(tmp_path):
    manager, llm, store, recent_path = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    done = AsyncMock()
    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done)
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
    store.apply_compression = MagicMock(side_effect=OSError("disk full"))

    async def done(name, snapshot, _ok, detailed, generation):
        compressed = await manager.compress_history(snapshot, name, detailed)
        assert compressed is not None
        assert await manager.merge_backup_memo(
            name, snapshot, compressed[0], expected_generation=generation,
        ) == "merged"
        await manager.acommit_compression_experiences(name, snapshot, compressed, generation)

    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done)
    assert "kept" in _read_recent(recent_path)[0].content


@pytest.mark.asyncio
async def test_theater_capsules_are_not_part_of_the_span(tmp_path):
    manager, _llm, store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    capsule = AIMessage(content="[20200101 Wed 00:00] a capsule",
                        metadata={"source": "theater_numeric_v2", "story_id": "s", "session_id": "1"})
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    real_apply, seen = store.apply_compression, []

    def spy(name, ops, **kwargs):
        outcome = real_apply(name, ops, **kwargs)
        seen.append((kwargs["fingerprint"], outcome["skipped"]))
        return outcome

    store.apply_compression = spy
    await manager.acommit_compression_experiences(NAME, [capsule, *snapshot], compressed)
    await manager.acommit_compression_experiences(NAME, snapshot, compressed)        # same span without it
    [card] = store.load_cards(NAME)
    assert card["event_start_at"].startswith("2026-12-02")
    # The same fingerprint both times, and the second commit stopped by it (not by the title happening to match).
    [(first, _), (second, skipped)] = seen
    assert first == second and skipped == "replayed"


# ── commit: the background path ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("status,written", [("merged", True), ("moot", False), ("failed", False)])
async def test_the_background_path_writes_cards_only_when_its_memo_merged(status, written):
    from app import memory_server

    snapshot = _conversation()
    generation = ("recent.json", 7)
    result = CompressionResult(SystemMessage(content="memo"), "s", [dict(CARD)])
    manager = MagicMock()
    manager.compress_history = AsyncMock(return_value=result)
    manager.merge_backup_memo = AsyncMock(return_value=status)
    manager.acommit_compression_experiences = AsyncMock()
    manager.enforce_hard_cap = AsyncMock()
    review = memory_server.review
    with patch.object(memory_server.runtime, "recent_history_manager", manager), \
            patch.object(review, "_generation_is_current", lambda _generation: True), \
            patch.object(review, "_record_compress_backup_failure", AsyncMock(return_value=1)), \
            patch.object(review, "_clear_compress_backup_failure", AsyncMock()), \
            patch("app.memory_server.long_term_sync.queue_capture", MagicMock()):
        await review._run_backup_compress(NAME, snapshot, False, generation)

    if written:
        # The generation the compression was admitted under goes along: the
        # commit refuses a character released since.
        manager.acommit_compression_experiences.assert_awaited_once_with(NAME, snapshot, result, generation)
    else:
        manager.acommit_compression_experiences.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_cards_for_a_character_released_since_the_compression_was_admitted(tmp_path):
    """Both commit paths reach the card write after awaits; the write would bring the directory back."""
    manager, _llm, store, recent_path = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    admitted = (recent_path, 3)
    with patch.object(recent_module.recent_file, "capture_recent_generation", lambda _path: (recent_path, 4)):
        await manager.acommit_compression_experiences(NAME, snapshot, compressed, admitted)
    assert store.load_cards(NAME) == []
    with patch.object(recent_module.recent_file, "capture_recent_generation", lambda _path: admitted):
        await manager.acommit_compression_experiences(NAME, snapshot, compressed, admitted)
    assert len(store.load_cards(NAME)) == 1


@pytest.mark.asyncio
async def test_the_deferred_callback_receives_the_admission_generation(tmp_path):
    manager, _llm, _store, recent_path = _make(tmp_path, [{"summary": "kept", "experiences": [CARD]}])
    _write_recent(recent_path, _conversation(pairs=4))
    done = AsyncMock()
    await manager.update_history([HumanMessage(content="still here")], NAME, on_compress_done=done)
    [call] = done.await_args_list
    generation = call.args[4]
    assert generation is not None
    assert os.path.normcase(generation[0]) == os.path.normcase(recent_path)


@pytest.mark.asyncio
async def test_a_card_write_for_a_directory_that_is_gone_fails_quietly(tmp_path):
    """Deleted between the generation check and the write: nothing is created, nothing raised."""
    import shutil

    manager, _llm, store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    shutil.rmtree(tmp_path / NAME)
    await manager.acommit_compression_experiences(NAME, snapshot, compressed)
    assert not (tmp_path / NAME).exists()


@pytest.mark.asyncio
async def test_a_cancelled_commit_waits_for_the_write_it_already_started(tmp_path):
    """Renaming or deleting a character cancels its tasks, then moves the directory.

    The cancel must not be reported while a worker thread is still writing:
    whoever cancelled would go on to move a directory that is being written.
    """
    import threading

    manager, _llm, store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    snapshot = _conversation()
    compressed = await manager.compress_history(snapshot, NAME)
    entered, release = threading.Event(), threading.Event()
    real_apply = store.apply_compression

    def slow_apply(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real_apply(*args, **kwargs)

    store.apply_compression = slow_apply
    task = asyncio.ensure_future(manager.acommit_compression_experiences(NAME, snapshot, compressed))
    assert await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done()                     # the cancel waits for the worker
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(store.load_cards(NAME)) == 1    # and the write it had started is complete


# ── what is never asked for cards ──────────────────────────────────────


@pytest.mark.asyncio
async def test_a_span_with_a_visit_diary_is_not_asked_for_cards(tmp_path):
    """The diary has its own card, erased with the person; one written from its text would not be."""
    manager, llm, _store, _ = _make(tmp_path, [{"summary": "s", "experiences": [CARD]}])
    diary = AIMessage(content="[20261202 Wed 21:00] We visited a friend and talked about films.",
                      metadata={"idempotency_key": "visit-debrief:" + "v" * 22})
    result = await manager.compress_history([*_conversation(), diary], NAME)
    assert "shared-experience catalog" not in llm.prompts[0]
    assert result.experience_ops == []          # whatever the model answered
    assert result[1] == "s"

    result = await manager.compress_history(_conversation(), NAME)
    assert "shared-experience catalog" in llm.prompts[-1]
    assert [op["title"] for op in result.experience_ops] == ["Dune"]


# ── the memo after a review ────────────────────────────────────────────


def test_a_reviewed_memo_keeps_the_words_it_is_recognized_by():
    original = SystemMessage(content="先前对话的备忘录: 眼下：在看《作品名》。")
    revised = recent_module._with_memo_prefix(original, SystemMessage(content="眼下：在看《作品名》第二集。"))
    assert revised.content == "先前对话的备忘录: 眼下：在看《作品名》第二集。"
    assert recent_module._is_memo_message(revised)
    # Already a memo, or never one to begin with: left as it is.
    kept = SystemMessage(content="Memo from prior conversations: Right now: watching.")
    assert recent_module._with_memo_prefix(original, kept) is kept
    plain = SystemMessage(content="a system line that is no memo")
    assert recent_module._with_memo_prefix(plain, SystemMessage(content="x")).content == "x"


def test_a_review_that_drops_the_prefix_still_saves_a_memo(tmp_path):
    """Through review_history itself: the model returns the memo entry without its opening words."""
    from tests.unit.test_review_history_memo_preservation import _FakeLLM, _make_manager, _read_disk

    dialogue = [HumanMessage(content="hi 1"), HumanMessage(content="hi 2"), AIMessage(content="ai 1"),
                AIMessage(content="ai 2"), HumanMessage(content="hi 3"), AIMessage(content="ai 3")]
    snapshot = [SystemMessage(content="先前对话的备忘录: 眼下：在看《作品名》。"), *dialogue]
    corrected = [{"role": "SYSTEM_MESSAGE", "content": "眼下：在看《作品名》第二集。"}] + [
        {"role": "Master" if isinstance(message, HumanMessage) else "Xiaoba", "content": message.content}
        for message in dialogue
    ]
    manager, name, _master = _make_manager(tmp_path, snapshot, _FakeLLM(corrected))
    status, _fingerprint = asyncio.run(manager.review_history(name, snapshot=list(snapshot)))
    assert status == "patched"
    saved = _read_disk(manager.log_file_path[name])[0]
    assert saved.content == "先前对话的备忘录: 眼下：在看《作品名》第二集。"
    assert recent_module._is_memo_message(saved)


DIARY_KEY = "visit-debrief:" + "v" * 22


def _review_with_a_diary(tmp_path, diary_entry, *, another_reply=None, extra=()):
    """Run review_history over a history holding one visit diary.

    ``diary_entry`` is what the model returns for the diary, ``another_reply``
    what it returns for the reply after it (both override the faithful
    entry); ``extra`` are entries it adds at the end.
    """
    from tests.unit.test_review_history_memo_preservation import _FakeLLM, _make_manager, _read_disk

    diary = AIMessage(content="[20261202 Wed 21:00] We visited a friend and talked about films.",
                      metadata={"idempotency_key": DIARY_KEY})
    snapshot = [HumanMessage(content="hi 1"), AIMessage(content="ai 1"), diary, HumanMessage(content="hi 2"),
                AIMessage(content="ai 2"), HumanMessage(content="hi 3"), AIMessage(content="ai 3")]
    corrected = []
    for index, message in enumerate(snapshot):
        entry = {"role": "Master" if isinstance(message, HumanMessage) else "Xiaoba", "content": message.content,
                 "source_index": index}
        if message is diary:
            entry = {**entry, **diary_entry}
        elif index == 4 and another_reply:
            entry = {**entry, **another_reply}
        corrected.append({key: value for key, value in entry.items() if value is not None})
    corrected.extend(extra)
    manager, name, _master = _make_manager(tmp_path, snapshot, _FakeLLM(corrected))
    status, _fingerprint = asyncio.run(manager.review_history(name, snapshot=list(snapshot)))
    return status, _read_disk(manager.log_file_path[name])


def test_a_reviewed_visit_diary_is_still_known_as_one(tmp_path):
    """Rewritten by a review, the diary must keep the key later compressions recognize it by."""
    status, saved = _review_with_a_diary(tmp_path, {"content": "[20261202 Wed 21:00] We visited a friend."})
    assert status == "patched"
    assert saved[2].content == "[20261202 Wed 21:00] We visited a friend."
    assert saved[2].metadata.get("idempotency_key") == DIARY_KEY
    assert experiences.has_keyed_visit_diary(saved) is True
    assert [message.metadata.get("idempotency_key") for index, message in enumerate(saved) if index != 2] == [None] * 6


def test_a_diary_returned_without_its_source_is_placed_when_only_one_place_is_left(tmp_path):
    status, saved = _review_with_a_diary(tmp_path, {"content": "We visited a friend.", "source_index": None})
    assert status == "patched"
    assert saved[2].content == "We visited a friend." and saved[2].metadata.get("idempotency_key") == DIARY_KEY


def test_a_review_that_cannot_say_which_message_is_the_diary_is_not_written(tmp_path):
    """Two rewritten replies come back without a source: either could be the diary, now without its key."""
    status, saved = _review_with_a_diary(
        tmp_path, {"content": "We visited a friend.", "source_index": None},
        another_reply={"content": "Something else entirely.", "source_index": None},
    )
    assert status != "patched"
    assert saved[2].content == "[20261202 Wed 21:00] We visited a friend and talked about films."
    assert saved[2].metadata.get("idempotency_key") == DIARY_KEY
    assert saved[4].content == "ai 2"


def test_a_copy_of_the_diary_added_without_a_source_is_not_written(tmp_path):
    """Every original is accounted for, and the model adds one more reply of its own: a diary without its key.

    The cut to capacity keeps the last messages, so the keyed diary may be
    among those it drops while the copy stays.
    """
    status, saved = _review_with_a_diary(
        tmp_path, {}, extra=[{"role": "Xiaoba", "content": "[20261202 Wed 21:00] We visited a friend and talked about films."}],
    )
    # A failure, which backs off; not a wasted review, which may run again at once on the same history.
    assert status == "failed"
    assert [message.metadata.get("idempotency_key") for message in saved].count(DIARY_KEY) == 1
    assert len(saved) == 7 and saved[2].metadata.get("idempotency_key") == DIARY_KEY


def test_a_memo_past_the_cap_keeps_its_end_as_well_as_its_start(tmp_path):
    """The older content after the divider sits at the end; a request kept there must still reach the model."""
    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "s"}])
    short = "Memo from prior conversations: Right now: watching.\n\n---\n\nMaster asked: never mention overtime."
    assert manager._render_message_content(SystemMessage(content=short)) == short
    # Within the cap nothing is touched, not even how the divider is spaced.
    tight = "Memo from prior conversations: Right now: watching.\n---\nMaster asked: never mention overtime.\n"
    assert manager._render_message_content(SystemMessage(content=tight)) == tight
    long_memo = ("Memo from prior conversations: OPENING " + "word " * 3000
                 + "\n\n---\n\nMaster asked: never mention overtime. CLOSING")
    rendered = manager._render_message_content(SystemMessage(content=long_memo))
    assert rendered.startswith("Memo from prior conversations: OPENING")
    assert "---" in rendered and rendered.rstrip().endswith("never mention overtime. CLOSING")
    assert len(rendered) < len(long_memo) / 2


def test_a_memo_past_the_cap_keeps_the_divider_in_front_of_its_older_content(tmp_path):
    """The divider may sit in the part a plain start-and-end cut drops; what follows would read as current."""
    from utils.tokenize import count_tokens

    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "s"}])
    memo = ("Memo from prior conversations: OPENING " + "new " * 1300 + "\n\n---\n\n"
            + "OLDSTART " + "old " * 700 + "Master asked: never mention overtime. CLOSING")
    rendered = manager._render_message_content(SystemMessage(content=memo))
    assert rendered.startswith("Memo from prior conversations: OPENING")
    newer, divider, older = rendered.partition("\n\n---\n\n")
    assert divider and "---" not in newer and "\n---" not in older
    assert older.startswith("OLDSTART") and older.rstrip().endswith("never mention overtime. CLOSING")
    assert count_tokens(rendered) <= recent_module.RECENT_MEMO_INPUT_MAX_TOKENS + 16
    # The part before the divider keeps its end too: a request written last there must not be cut off.
    asked_last = ("Memo from prior conversations: OPENING " + "new " * 1600 + "Master asked: never mention overtime."
                  + "\n\n---\n\n" + "OLDSTART " + "old " * 100)
    kept = manager._render_message_content(SystemMessage(content=asked_last))
    newer, _divider, older = kept.partition("\n\n---\n\n")
    assert newer.startswith("Memo from prior conversations: OPENING")
    assert newer.rstrip().endswith("Master asked: never mention overtime.") and older.startswith("OLDSTART")
    # Without a divider there is nothing to keep apart: start and end, as before.
    plain = "Memo from prior conversations: OPENING " + "word " * 3000 + "CLOSING"
    cut = manager._render_message_content(SystemMessage(content=plain))
    assert cut.startswith("Memo from prior conversations: OPENING") and cut.rstrip().endswith("CLOSING")
    assert "\n---\n" not in cut


def test_a_memo_without_its_prefix_would_be_cut_like_any_message(tmp_path):
    """Why the prefix matters: only a recognized memo gets the memo budget."""
    manager, _llm, _store, _ = _make(tmp_path, [{"summary": "s"}])
    body = "word " * 900
    recognized = manager._render_message_content(SystemMessage(content="Memo from prior conversations: " + body))
    unrecognized = manager._render_message_content(SystemMessage(content=body))
    assert len(recognized) > len(unrecognized) * 1.5
