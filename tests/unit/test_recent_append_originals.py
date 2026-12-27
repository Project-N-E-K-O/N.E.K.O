"""Synthetic recent history across append, marker replacement and reopening."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import recent
from tests.unit.test_recent_file_lock import _make_manager
from utils import recent_file
from utils.llm_client import AIMessage, HumanMessage, messages_from_dict, messages_to_dict


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
MARKER = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(recent, "assert_cloudsave_writable", lambda *args, **kwargs: None)
    manager, name, path = _make_manager(tmp_path)
    rows = [
        {"type": "human", "legacy": 1, "data": {
            "content": [{"type": "text", "text": " 原句\n🖋 "}, {"type": "extension", "value": 5}],
            "future": {"v": "old"}, "additional_kwargs": {},
            "metadata": {"memory_message_id": "synthetic-one", MARKER: "first"},
        }},
        {"role": "assistant", "content": "second", "unknown": [1, None],
         "metadata": {"memory_message_id": "synthetic-two"}},
    ]
    Path(path).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return manager, name, Path(path), rows


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("setting", [None, "0", "1"])
async def test_append_and_reopen(archive, tmp_path, monkeypatch, setting):
    manager, name, path, rows = archive
    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    await manager.update_history([HumanMessage("third")], name, compress=False)
    expected = rows if setting in (None, "1") else messages_to_dict(messages_from_dict(rows))
    assert _read(path) == expected + messages_to_dict([HumanMessage("third")])
    reopened, _, _ = _make_manager(tmp_path)
    assert [m.content for m in reopened.get_recent_history(name)] == [
        rows[0]["data"]["content"], "second", "third",
    ]


async def test_settle_previous_turn_then_move_marker_to_new_message(archive):
    manager, name, path, rows = archive
    await manager.update_history([], name, compress=False, boundary_id="second")
    expected = deepcopy(rows)
    del expected[0]["data"]["metadata"][MARKER]
    expected[1]["metadata"][MARKER] = "second"
    assert _read(path) == expected
    await manager.update_history([HumanMessage("third")], name, compress=False, boundary_id="third")
    del expected[1]["metadata"][MARKER]
    assert _read(path) == expected + messages_to_dict([HumanMessage("third", metadata={MARKER: "third"})])


async def test_failed_write_retries_once_across_keyed_append(archive, monkeypatch):
    manager, name, path, rows = archive

    def fail(*args, **kwargs):
        raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        patch.setattr(recent_file, "write_recent_payload_unlocked", fail)
        with pytest.raises(recent.RecentHistoryPendingError):
            await manager.update_history([HumanMessage("queued")], name, compress=False,
                                         boundary_id="pending", defer_summary=True)
    assert _read(path) == rows
    key = "visit-debrief:" + "a" * 22
    note = AIMessage("note", metadata={recent_file.RECENT_IDEMPOTENCY_META_KEY: key})
    assert await manager.append_keyed([note], name, key) == "written"
    assert await manager.append_keyed([note], name, key) == "present"
    expected = deepcopy(rows)
    del expected[0]["data"]["metadata"][MARKER]
    assert _read(path) == expected + messages_to_dict([HumanMessage("queued", metadata={MARKER: "pending"}), note])


async def test_legacy_scalar_is_wrapped_only_when_it_needs_a_marker(archive):
    manager, name, path, _ = archive
    scalar = {"type": "human", "data": "  原句\n", "extension": {"v": 1}}
    path.write_text(json.dumps([scalar]), encoding="utf-8")
    await manager.update_history([], name, compress=False, boundary_id="settle")
    assert _read(path) == [{**scalar, "data": {"content": scalar["data"], "metadata": {MARKER: "settle"}}}]


@pytest.mark.parametrize("legacy", [
    "  早期原句 🖋\n",
    {"type": "human", "content": " 原句 ", "extension": {"v": [1, 2]}},
])
async def test_legacy_fallback_row_can_settle_and_append(archive, tmp_path, legacy):
    manager, name, path, rows = archive
    path.write_text(json.dumps([rows[0], legacy], ensure_ascii=False), encoding="utf-8")
    previous = messages_from_dict([legacy])[0]
    await manager.update_history([], name, compress=False, boundary_id="settle")
    assert messages_from_dict(_read(path))[1].metadata[MARKER] == "settle"
    await manager.update_history([HumanMessage("third")], name, compress=False)
    stored = _read(path)
    del rows[0]["data"]["metadata"][MARKER]
    assert stored[0] == rows[0]
    assert stored[2:] == messages_to_dict([HumanMessage("third")])
    if isinstance(legacy, dict):
        assert all(stored[1][key] == value for key, value in legacy.items())
    reopened, _, _ = _make_manager(tmp_path)
    settled = reopened.get_recent_history(name)[1]
    assert (settled.type, settled.content) == (previous.type, previous.content)
    assert settled.metadata[MARKER] == "settle"


async def test_flush_before_rename_keeps_unchanged_disk_prefix(archive, monkeypatch):
    manager, name, path, rows = archive

    def fail(*args, **kwargs):
        raise OSError("synthetic write failure")

    with monkeypatch.context() as patch:
        patch.setattr(recent_file, "write_recent_payload_unlocked", fail)
        await manager.update_history([HumanMessage("pending")], name, compress=False)
    assert _read(path) == rows
    await manager.flush_pending_for_rename(name, deadline=asyncio.get_running_loop().time() + 10)
    assert _read(path) == rows + messages_to_dict([HumanMessage("pending")])


@pytest.mark.parametrize("enabled, omit_middle", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("dated", [False, True], ids=["plain", "dated"])
async def test_review_keeps_unchanged_rows_and_tail(archive, tmp_path, monkeypatch, enabled, omit_middle, dated):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    manager, name, path, _ = archive
    rows = [
        {"type": "human", "legacy": 1, "data": {"content": "原句一", "future": {"v": 1}}},
        {"role": "assistant", "content": "原句二", "extra": [2, None]},
        {"type": "human", "data": {"content": "旧句", "additional_kwargs": {}}},
        {"role": "assistant", "content": "未参与校对", "extra": {"v": 3}},
    ]
    # Dated rows require proven sources. Keep the ordinary unmarked case too.
    origins = {}
    if dated:
        for index, body in enumerate((rows[0]["data"], rows[1], rows[3]), start=1):
            origins[body["content"]] = body["metadata"] = {
                "memory_message_id": f"synthetic-{index}",
                "recent_memory_id": f"{index:032x}",
                "recent_memory_time": str(1_710_000_000 + index),
            }
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    source = (await manager.aget_recent_history(name))[:3]
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    await manager.update_history([HumanMessage("新增")], name, compress=False)
    expected = rows if enabled else messages_to_dict(messages_from_dict(rows))
    expected = expected + messages_to_dict([HumanMessage("新增")])
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    corrected = [
        {"source_index": 0, "role": "human", "content": "原句一"},
        {"source_index": 1, "role": name, "content": "原句二"},
        {"source_index": 2, "role": "human", "content": "新句"},
    ]
    if omit_middle:
        del corrected[1]  # The first source now lands in the second slot.

    class Review:
        async def ainvoke(self, prompt, **kwargs):
            return SimpleNamespace(content=json.dumps({"explanation": "校对", "corrected_dialogue": corrected}))

        async def aclose(self):
            pass

    manager._get_review_llm = lambda *args, **kwargs: Review()
    status, _ = await manager.review_history(name, snapshot=source)
    assert status == "patched"
    expected[2] = messages_to_dict([HumanMessage("新句")])[0]
    if omit_middle:
        del expected[1]
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    reopened, _, _ = _make_manager(tmp_path)
    messages = await reopened.aget_recent_history(name)
    original = ["原句一"] if omit_middle else ["原句一", "原句二"]
    assert [m.content for m in messages] == [*original, "新句", "未参与校对", "新增"]
    assert [m.metadata for m in messages] == [origins.get(m.content, {}) for m in messages]
