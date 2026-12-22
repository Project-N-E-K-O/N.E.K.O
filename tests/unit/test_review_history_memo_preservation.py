# -*- coding: utf-8 -*-
"""Regression tests for review_history's memo (head SystemMessage) preservation.

Bug (scenario D): when ``snapshot`` started with a SystemMessage memo and
nothing intervened to break the fingerprint chain at index 0, the
``_compute_review_capacity`` walk matched all the way through the head
SystemMessage (snapshot[0] == current[0] for the same memo), so the
replacement window covered the memo slot. The review LLM is told (via
``<key point 3>``) to preserve the memo, returning it in ``corrected_dialogue`` with
role ``SYSTEM_MESSAGE``, but the patching loop dropped any system role
unconditionally — leaving the memo slot empty in ``new_history`` and the
on-disk recent file ended up with no memo.

Fix: accept LLM's SystemMessage output into ``corrected_messages``, plus
defensive restore from snapshot[0] if LLM hallucinates a delete.
"""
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


# ─────────────── stub LLM ───────────────


class _FakeLLM:
    """Minimal stand-in for the review LLM. ``ainvoke`` returns a canned
    JSON string with the prescribed ``corrected_dialogue`` shape."""

    def __init__(self, corrected_dialogue: list[dict], explanation: str = "test"):
        self._payload = json.dumps(
            {"explanation": explanation, "corrected_dialogue": corrected_dialogue},
            ensure_ascii=False,
        )

    async def ainvoke(self, prompt: str, **kwargs: Any) -> Any:
        class _R:
            content: str

        r = _R()
        r.content = self._payload
        return r

    async def aclose(self) -> None:
        return None


# ─────────────── manager builder bypassing __init__ ───────────────


def _make_manager(tmp_path: Path, snapshot: list, fake_llm: _FakeLLM) -> tuple[
    CompressedRecentHistoryManager, str, str,
]:
    """Build a CompressedRecentHistoryManager without touching ConfigManager.

    ``snapshot`` is written to disk as ``recent.json`` so that
    ``aget_recent_history`` reads it back as ``current``. The fake LLM is
    bound via ``_get_review_llm``. ``name_mapping`` mirrors the real
    config_manager output.
    """
    character_name = "Xiaoba"
    master = "Master"
    file_path = str(tmp_path / "recent.json")
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(messages_to_dict(snapshot), f, ensure_ascii=False)

    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = object()  # only used by assert_cloudsave_writable (patched)
    mgr.max_history_length = 10
    mgr.compress_threshold = 15
    mgr.log_file_path = {character_name: file_path}
    mgr.name_mapping = {
        "human": master,
        "ai": character_name,
        "system": "SYSTEM_MESSAGE",
    }
    mgr.user_histories = {character_name: list(snapshot)}
    mgr._get_review_llm = lambda: fake_llm  # type: ignore[method-assign]
    return mgr, character_name, master


def _read_disk(file_path: str) -> list:
    with open(file_path, encoding="utf-8") as f:
        return messages_from_dict(json.load(f))


# ─────────────── tests ───────────────


@pytest.fixture(autouse=True)
def _patch_cloudsave(monkeypatch):
    """Stub out the cloudsave gate so we don't need a real ConfigManager.

    The old ``aget_recent_history`` stub here is gone on purpose: the review
    commit now reads the file directly inside its critical section, so the stub
    was no longer on the code path and would have read as "this fixture controls
    ``current``" while controlling nothing.
    """
    monkeypatch.setattr(
        "memory.recent.assert_cloudsave_writable",
        lambda *a, **kw: None,
    )


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("live_in_review", [False, True])
def test_review_deleting_the_settled_tail_preserves_the_logical_cutoff(tmp_path, live_in_review):
    from app.memory_server.routes import _recent_history_until
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    current = [
        HumanMessage("keep"), AIMessage("redundant", metadata={boundary: "B"}),
        HumanMessage("live"), AIMessage("new reply"),
    ]
    snapshot = current if live_in_review else current[:2]
    corrected = [
        {"role": m.type, "content": m.content, "source_index": i}
        for i, m in enumerate(snapshot) if i != 1
    ]
    manager, name, _ = _make_manager(tmp_path, current, _FakeLLM(corrected))
    status, _ = _run(manager.review_history(name, snapshot=snapshot))
    assert status == "patched"
    saved = _read_disk(manager.log_file_path[name])
    assert [m.content for m in saved] == ["keep", "live", "new reply"]
    assert [m.content for m in _recent_history_until(saved, "B", name)] == ["keep"]
    assert [m.metadata.get(boundary) for m in saved] == ["B", None, None]


def test_review_reanchors_ordered_boundaries_only_on_verified_dialogue(tmp_path):
    from app.memory_server.routes import _recent_history_until
    from memory.message_sources import THEATER_MEMORY_SOURCE
    from utils.recent_file import RECENT_IDEMPOTENCY_META_KEY, RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    snapshot = [
        HumanMessage("first"), AIMessage("redundant", metadata={boundary: "A"}),
        HumanMessage("second"), HumanMessage("tap", metadata={"source": "avatar_interaction"}),
        AIMessage("diary", metadata={RECENT_IDEMPOTENCY_META_KEY: "visit-debrief:" + "a" * 22}),
        AIMessage("also redundant", metadata={boundary: "B"}), HumanMessage("live"),
    ]
    current = snapshot[:5] + [AIMessage("scene", metadata={"source": THEATER_MEMORY_SOURCE})] + snapshot[5:]
    manager, name, _ = _make_manager(tmp_path, current, _FakeLLM([]))
    sources = [0, 2, 3, 4, 6]
    edits = [type(snapshot[i])(snapshot[i].content, metadata={boundary: "forged"}) for i in sources]
    status, _, _ = manager._commit_review_locked(
        manager.log_file_path[name], name, snapshot, edits, source_indexes=sources,
    )
    assert status == "patched"
    saved = _read_disk(manager.log_file_path[name])
    assert [(m.content, m.metadata[boundary]) for m in saved if boundary in m.metadata] == [
        ("first", "A"), ("second", "B"),
    ]
    assert saved[-1].content == "live"
    assert _recent_history_until(saved, "B", name) == saved[:-1]


def test_review_uses_current_cutoff_after_concurrent_compression_and_settlement(tmp_path):
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    snapshot = [
        HumanMessage("old"), AIMessage("archived"), HumanMessage("keep", metadata={boundary: "stale"}),
        AIMessage("redundant"), HumanMessage("live"), AIMessage("new reply"),
    ]
    current = [
        SystemMessage("memo"), HumanMessage("keep"), AIMessage("redundant", metadata={boundary: "B"}),
        *snapshot[4:],
    ]
    manager, name, _ = _make_manager(tmp_path, current, _FakeLLM([]))
    sources = [2, 4, 5]
    status, _, _ = manager._commit_review_locked(
        manager.log_file_path[name], name, snapshot, [snapshot[i] for i in sources], source_indexes=sources,
    )
    assert status == "patched"
    assert [(m.content, m.metadata.get(boundary)) for m in _read_disk(manager.log_file_path[name])] == [
        ("memo", None), ("keep", "B"), ("live", None), ("new reply", None),
    ]


@pytest.mark.parametrize("compressed", [False, True])
def test_review_preserves_last_boundary_row_when_only_live_edits_survive(tmp_path, compressed):
    from app.memory_server.routes import _recent_history_until
    from memory.message_sources import THEATER_MEMORY_SOURCE
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    snapshot = [HumanMessage("settled"), AIMessage("tail", metadata={boundary: "B"}), HumanMessage("live")]
    scene = AIMessage("scene", metadata={"source": THEATER_MEMORY_SOURCE})
    current = [snapshot[0], snapshot[1], scene, snapshot[2]]
    if compressed:
        snapshot.insert(0, HumanMessage("archived"))
        current.insert(0, SystemMessage("memo"))
    manager, name, _ = _make_manager(tmp_path, current, _FakeLLM([]))
    path = manager.log_file_path[name]
    status, _, detail = manager._commit_review_locked(
        path, name, snapshot, [HumanMessage("edited")], source_indexes=[len(snapshot) - 1],
    )
    assert status == "patched", detail
    saved = _read_disk(path)
    prefix = ["memo"] if compressed else []
    assert [m.content for m in saved] == prefix + ["tail", "scene", "edited"]
    assert [m.content for m in _recent_history_until(saved, "B", name)] == prefix + ["tail", "scene"]
    assert [m.content for m in saved if boundary in m.metadata] == ["tail"]


def test_review_does_not_reverse_two_cutoffs_around_a_reordered_action(tmp_path):
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    snapshot = [
        HumanMessage("first", metadata={boundary: "A"}), AIMessage("tail", metadata={boundary: "B"}),
        HumanMessage("tap", metadata={"source": "avatar_interaction"}), HumanMessage("live"),
    ]
    manager, name, _ = _make_manager(tmp_path, snapshot, _FakeLLM([]))
    path = manager.log_file_path[name]
    sources = [2, 0, 3]
    status, _, _ = manager._commit_review_locked(
        path, name, snapshot, [snapshot[i] for i in sources], source_indexes=sources,
    )
    assert status == "patched"
    assert [(m.content, m.metadata.get(boundary)) for m in _read_disk(path)] == [
        ("tap", None), ("first", "A"), ("tail", "B"), ("live", None),
    ]


@pytest.mark.parametrize("sources", [[2, 0], [-1, 2]])
def test_review_refuses_an_unprovable_settlement_cutoff(tmp_path, sources):
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    snapshot = [HumanMessage("settled"), AIMessage("tail", metadata={boundary: "B"}), HumanMessage("live")]
    manager, name, _ = _make_manager(tmp_path, snapshot, _FakeLLM([]))
    path = manager.log_file_path[name]
    before = Path(path).read_bytes()
    status, _, _ = manager._commit_review_locked(
        path, name, snapshot, [HumanMessage(f"edited {i}") for i in sources], source_indexes=sources,
    )
    assert status == "failed"
    assert Path(path).read_bytes() == before


def test_review_keeps_verified_avatar_action_outside_the_live_cache(tmp_path):
    from app.memory_server.routes import _recent_history_until
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    action = "[Master poked you]"
    snapshot = [
        HumanMessage("hello"), AIMessage("hi"),
        HumanMessage("last"), AIMessage("ack", metadata={RECENT_SUMMARY_BOUNDARY_META_KEY: "hot"}),
        HumanMessage(action, metadata={"source": "avatar_interaction"}),
        AIMessage("already cached"),
    ]
    corrected = [
        {"role": "Master" if isinstance(m, HumanMessage) else "Xiaoba", "content": m.content,
         "source_index": i}
        for i, m in enumerate(snapshot)
    ]
    manager, name, _master = _make_manager(tmp_path, snapshot, _FakeLLM(corrected))
    status, _ = _run(manager.review_history(name, snapshot=list(snapshot)))
    assert status == "patched"
    saved = _read_disk(manager.log_file_path[name])
    assert saved[-2].metadata.get("source") == "avatar_interaction"
    assert [m.content for m in _recent_history_until(saved, "hot", name)] == [m.content for m in snapshot[:-1]]


@pytest.mark.parametrize("game_role", [HumanMessage, AIMessage])
def test_review_keeps_game_archive_visible_after_a_settlement(tmp_path, game_role):
    from app.memory_server.routes import _recent_history_until
    from memory.message_sources import GAME_ARCHIVE_TAIL_SOURCE, THEATER_MEMORY_SOURCE
    from utils.recent_file import RECENT_IDEMPOTENCY_META_KEY, RECENT_SUMMARY_BOUNDARY_META_KEY as boundary

    ordinary = [
        HumanMessage("keep"), AIMessage("redundant", metadata={boundary: "B"}),
        game_role("archive", metadata={"source": GAME_ARCHIVE_TAIL_SOURCE}),
        AIMessage("diary", metadata={RECENT_IDEMPOTENCY_META_KEY: "visit-debrief:" + "a" * 22}),
        HumanMessage("already cached"),
    ]
    snapshot = ordinary[:3] + [AIMessage("scene", metadata={"source": THEATER_MEMORY_SOURCE})] + ordinary[3:]
    corrected = [
        {"role": m.type, "content": m.content, "source_index": i}
        for i, m in enumerate(ordinary) if i != 1
    ]
    manager, name, _ = _make_manager(tmp_path, snapshot, _FakeLLM(corrected))
    status, _ = _run(manager.review_history(name, snapshot=list(snapshot)))
    assert status == "patched"
    saved = _read_disk(manager.log_file_path[name])
    assert [m.content for m in saved] == ["keep", "archive", "scene", "diary", "already cached"]
    assert saved[0].metadata.get(boundary) == "B"
    assert saved[1].metadata.get("source") == GAME_ARCHIVE_TAIL_SOURCE
    assert _recent_history_until(saved, "B", name) == saved[:-1]


@pytest.mark.parametrize("archived_in_snapshot", [False, True])
def test_review_refuses_changed_game_archive_provenance(tmp_path, archived_in_snapshot):
    from memory.message_sources import GAME_ARCHIVE_TAIL_SOURCE

    plain = HumanMessage("same")
    archive = HumanMessage("same", metadata={"source": GAME_ARCHIVE_TAIL_SOURCE})
    snapshot, current = (archive, plain) if archived_in_snapshot else (plain, archive)
    manager, name, _ = _make_manager(tmp_path, [current], _FakeLLM([]))
    path = manager.log_file_path[name]
    status, _, _ = manager._commit_review_locked(
        path, name, [snapshot], [plain], source_indexes=[0], truncated_source_indexes={0},
    )
    assert status == "failed"
    assert _read_disk(path) == [current]


@pytest.mark.parametrize("source", ["avatar_interaction", "game_archive_tail"])
@pytest.mark.parametrize("source_index", [0, 20])
def test_unverified_source_tag_does_not_survive_review(tmp_path, source_index, source):
    snapshot = [HumanMessage("plain")]
    manager, name, _ = _make_manager(tmp_path, snapshot, _FakeLLM([]))
    replacement = HumanMessage("plain", metadata={"source": source})
    status, _, _ = manager._commit_review_locked(
        manager.log_file_path[name], name, snapshot, [replacement], source_indexes=[source_index],
    )
    assert status == "patched"
    assert "source" not in _read_disk(manager.log_file_path[name])[0].metadata


def test_memo_preserved_when_snapshot_has_head_system_and_llm_returns_it(tmp_path):
    """Scenario D: snapshot=[memo, dialogue...]; current identical (no
    parallel compress); LLM returns memo at head of corrected_dialogue.
    Expect: head SystemMessage survives, edited content from LLM applied."""
    memo = "先前对话的备忘录: 用户喜欢深夜聊天。"
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 1"),
        AIMessage(content="ai 2"),
        HumanMessage(content="hi 3"),
        AIMessage(content="ai 3"),
    ]
    edited_memo = "先前对话的备忘录: 该用户偏好夜聊。"
    corrected = [
        {"role": "SYSTEM_MESSAGE", "content": edited_memo},
        {"role": "Master", "content": "hi 1"},
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Xiaoba", "content": "ai 2"},
        {"role": "Master", "content": "hi 3"},
        {"role": "Xiaoba", "content": "ai 3"},
    ]
    fake_llm = _FakeLLM(corrected)
    mgr, name, _master = _make_manager(tmp_path, snapshot, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    assert isinstance(final[0], SystemMessage), f"head must remain system, got {type(final[0]).__name__}"
    assert final[0].content == edited_memo, "LLM-edited memo content should be applied"
    assert len(final) == len(snapshot), "no concurrent change → length unchanged"


def test_memo_restored_when_llm_hallucinates_delete(tmp_path):
    """Scenario D defensive case: LLM ignores <key point 3> and omits the system
    entry from corrected_dialogue. Expect: snapshot[0] memo is restored
    (don't allow LLM to silently drop the memo)."""
    memo = "先前对话的备忘录: keep me."
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 1"),
        AIMessage(content="ai 2"),
        HumanMessage(content="hi 3"),
        AIMessage(content="ai 3"),
    ]
    # LLM forgot the system entry entirely.
    corrected = [
        {"role": "Master", "content": "hi 1"},
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Xiaoba", "content": "ai 2"},
        {"role": "Master", "content": "hi 3"},
        {"role": "Xiaoba", "content": "ai 3"},
    ]
    fake_llm = _FakeLLM(corrected)
    mgr, name, _master = _make_manager(tmp_path, snapshot, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    assert isinstance(final[0], SystemMessage), "memo must be restored from snapshot"
    assert final[0].content == memo, "restored memo should be original (not LLM's omission)"


def test_empty_llm_output_falls_through_to_white_review(tmp_path):
    """An empty corrected_dialogue from the LLM signals \"delete the entire section\"; the original design
    handled this as a white review when take_count == 0 (no disk write and no fingerprint update).

    Regression: the normalization fallback must intervene only when corrected_messages is non-empty,
    otherwise an empty list would be forcibly replaced with [snapshot[0]], bypassing the white-review gate and erasing the conversation pane
    so only the memo remains (CodeRabbit Critical).
    """
    memo = "先前对话的备忘录: original."
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        AIMessage(content="ai 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 2"),
    ]
    on_disk_before = list(snapshot)
    fake_llm = _FakeLLM([])  # LLM returns empty
    mgr, name, _master = _make_manager(tmp_path, on_disk_before, fake_llm)

    status, fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "white", f"空 corrected → 应走 white review，实际 {status}"
    assert fp is None
    # Disk contents remain untouched
    final = _read_disk(mgr.log_file_path[name])
    assert len(final) == len(on_disk_before)
    assert isinstance(final[0], SystemMessage) and final[0].content == memo


def test_pre_compression_drops_hallucinated_system(tmp_path):
    """History has not been compacted yet (snapshot[0] is not a SystemMessage), but the LLM hallucinated
    a system line: it must be dropped and the old filter behavior restored. Otherwise normalization does not run,
    and the fake memo is injected into the uncompacted conversation and contaminates downstream context (Codex P2)."""
    snapshot = [
        HumanMessage(content="hi 1"),
        AIMessage(content="ai 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 2"),
        HumanMessage(content="hi 3"),
        AIMessage(content="ai 3"),
    ]
    corrected = [
        {"role": "Master", "content": "hi 1"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "SYSTEM_MESSAGE", "content": "fake hallucinated memo"},  # Hallucination
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 2"},
        {"role": "Master", "content": "hi 3"},
        {"role": "Xiaoba", "content": "ai 3"},
    ]
    fake_llm = _FakeLLM(corrected)
    mgr, name, _master = _make_manager(tmp_path, snapshot, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    # No SystemMessage may appear anywhere (snapshot has none, so result must not either)
    assert not any(isinstance(m, SystemMessage) for m in final), \
        f"幻觉 system 必须被 drop，实际 final={[type(m).__name__ for m in final]}"


def test_only_system_no_dialogue_falls_through_to_white_review(tmp_path):
    """If the LLM returns only a system message and no conversation ≡ an empty list (semantically, \"delete the whole conversation\"),
    use white review.

    Regression: normalization must not \"repair\" this bad output into [SystemMessage], or
    length=1 would bypass the take_count==0 white-review gate, wiping the conversation pane and leaving only the memo
    （Codex P1）。
    """
    memo = "先前对话的备忘录: original."
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        AIMessage(content="ai 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 2"),
    ]
    on_disk_before = list(snapshot)
    fake_llm = _FakeLLM([
        {"role": "SYSTEM_MESSAGE", "content": "memo only, no dialogue"},
    ])
    mgr, name, _master = _make_manager(tmp_path, on_disk_before, fake_llm)

    status, fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "white", f"只返 system → 应走 white review，实际 {status}"
    assert fp is None
    # Disk remains unchanged
    final = _read_disk(mgr.log_file_path[name])
    assert len(final) == len(on_disk_before)
    assert isinstance(final[0], SystemMessage) and final[0].content == memo
    # Conversation pane remains unchanged
    assert [type(m).__name__ for m in final[1:]] == ["HumanMessage", "AIMessage", "HumanMessage", "AIMessage"]


def test_memo_promoted_when_llm_misplaces_it_in_middle(tmp_path):
    """LLM hallucinates by putting SystemMessage at index 1 instead of 0.
    Expect: it gets promoted to head of corrected_messages."""
    memo = "先前对话的备忘录: 用户喜欢深夜聊天。"
    misplaced_memo = "先前对话的备忘录: 用户偏好夜聊。"
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 1"),
        AIMessage(content="ai 2"),
        HumanMessage(content="hi 3"),
        AIMessage(content="ai 3"),
    ]
    corrected = [
        {"role": "Master", "content": "hi 1"},
        {"role": "SYSTEM_MESSAGE", "content": misplaced_memo},  # Misaligned
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Xiaoba", "content": "ai 2"},
        {"role": "Master", "content": "hi 3"},
        {"role": "Xiaoba", "content": "ai 3"},
    ]
    fake_llm = _FakeLLM(corrected)
    mgr, name, _master = _make_manager(tmp_path, snapshot, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    assert isinstance(final[0], SystemMessage), "memo 必须在头部"
    assert final[0].content == misplaced_memo, "用 LLM 给的（首条 system）"
    # No SystemMessage may appear at any other position
    assert not any(isinstance(m, SystemMessage) for m in final[1:])


def test_memo_dedup_when_llm_returns_multiple_systems(tmp_path):
    """LLM returns several SystemMessages. Expect: keep only the first as the leading memo."""
    memo = "先前对话的备忘录: 原文。"
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 1"),
        AIMessage(content="ai 2"),
        HumanMessage(content="hi 3"),
        AIMessage(content="ai 3"),
    ]
    corrected = [
        {"role": "SYSTEM_MESSAGE", "content": "memo v1"},
        {"role": "Master", "content": "hi 1"},
        {"role": "SYSTEM_MESSAGE", "content": "memo v2 (bogus)"},  # Extra output
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Xiaoba", "content": "ai 2"},
        {"role": "Master", "content": "hi 3"},
        {"role": "Xiaoba", "content": "ai 3"},
    ]
    fake_llm = _FakeLLM(corrected)
    mgr, name, _master = _make_manager(tmp_path, snapshot, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    sys_msgs = [m for m in final if isinstance(m, SystemMessage)]
    assert len(sys_msgs) == 1, f"应只剩 1 条 system，实际 {len(sys_msgs)}"
    assert isinstance(final[0], SystemMessage)
    # The first one is kept. It came back without the words a memo is recognized
    # by, so it gets the prefix of the memo it replaces: saved without it, the
    # memo would be cut like an ordinary message at the next compression.
    assert final[0].content == "先前对话的备忘录: memo v1", "只留首条作为头部 memo"


def test_memo_preserved_with_concurrent_append(tmp_path):
    """Scenario D + parallel append: snapshot=[memo, dialogue]; current=
    snapshot+1 new message added during review. Expect: memo + edited
    dialogue + new appended message all coexist."""
    memo = "先前对话的备忘录: hello world."
    snapshot = [
        SystemMessage(content=memo),
        HumanMessage(content="hi 1"),
        AIMessage(content="ai 1"),
        HumanMessage(content="hi 2"),
        AIMessage(content="ai 2"),
    ]
    # Simulate a new user message being written to disk while the review LLM is running
    appended = HumanMessage(content="brand new")
    current_on_disk = list(snapshot) + [appended]
    fake_llm = _FakeLLM([
        {"role": "SYSTEM_MESSAGE", "content": memo},
        {"role": "Master", "content": "hi 1"},
        {"role": "Xiaoba", "content": "ai 1"},
        {"role": "Master", "content": "hi 2"},
        {"role": "Xiaoba", "content": "ai 2"},
    ])
    mgr, name, _master = _make_manager(tmp_path, current_on_disk, fake_llm)

    status, _fp = _run(mgr.review_history(name, snapshot=list(snapshot)))

    assert status == "patched"
    final = _read_disk(mgr.log_file_path[name])
    assert isinstance(final[0], SystemMessage)
    assert final[0].content == memo
    assert final[-1].content == "brand new", "appended message must survive review patch"
    assert len(final) == len(snapshot) + 1
