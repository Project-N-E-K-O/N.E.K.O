"""End-of-day snapshots of a nekobox run: the copy, the day-to-day difference, cutting back and restoring.

Plain files below ``tmp_path``; no stack and no model.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from tests.nekobox import snapshots

CHARACTER = "奈奈"
NL = b"\n"


def _write(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (dict, list)):
        path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    else:
        path.write_bytes(data)


def _fact(number: int, text: str, **extra) -> dict:
    return {"id": f"fact_{number}", "text": text, **extra}


def _root(tmp_path, *, facts, reflections=(), persona=None):
    root = tmp_path / "run" / "root"
    memory = root / "memory" / CHARACTER
    _write(memory / "facts.json", list(facts))
    _write(memory / "reflections.json", list(reflections))
    _write(memory / "persona.json", persona or {"master": {"facts": []}, "neko": {"facts": []}})
    _write(memory / "recent.json", [{"type": "human", "data": {"content": "hi"}}])
    _write(root / "config" / "core_config.json", {"coreApi": "free"})
    _write(root / "logs" / "memory.log", b"a log line\n")
    _write(root / "config" / "user_preferences.json.lock", b"")
    _write(memory / ".nekotmp1a2b3c4d.tmp", b"half of an atomic write")
    _write(memory / "notes.tmpl.json", {"kept": True})
    database = sqlite3.connect(memory / "time_indexed.db")
    database.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, text TEXT)")
    database.execute("INSERT INTO turns (text) VALUES ('hello')")
    database.commit()
    database.close()
    return root


def test_a_snapshot_copies_the_root_without_logs_and_indexes_the_memory(tmp_path):
    root = _root(tmp_path, facts=[_fact(1, "她养了一只仓鼠"), _fact(2, "她住在徐汇")])
    run_dir = tmp_path / "run"
    meta = snapshots.take(
        run_dir, root, day=1, sim_time="2027-03-02T04:00:00", character_name=CHARACTER, stack_running=True,
        checkpoint={"version": 1, "next_session": 4},
    )
    copy = snapshots.day_dir(run_dir, 1) / "root"
    assert (copy / "memory" / CHARACTER / "facts.json").is_file() and (copy / "config" / "core_config.json").is_file()
    assert not (copy / "logs").exists() and not (copy / "config" / "user_preferences.json.lock").exists()
    # The temp file of a write in progress is left out; a file that merely has "tmp" in its name is not.
    assert not (copy / "memory" / CHARACTER / ".nekotmp1a2b3c4d.tmp").exists()
    assert (copy / "memory" / CHARACTER / "notes.tmpl.json").is_file()
    # The database is a database again, not a torn copy of one.
    database = sqlite3.connect(copy / "memory" / CHARACTER / "time_indexed.db")
    assert database.execute("SELECT text FROM turns").fetchall() == [("hello",)]
    database.close()
    assert meta["counts"] == {"facts": 2, "reflections": 0, "persona": 0}
    assert meta["changes"]["facts"] == {"added": 2, "removed": 0, "changed": 0} and meta["against_day"] is None
    assert meta["resumable"] is True and snapshots.list_days(run_dir) == [1]
    assert snapshots.latest_resumable(run_dir) == (1, {"version": 1, "next_session": 4})
    index = snapshots.read_index(run_dir, 1)
    assert index["collections"]["facts"]["fact_1"]["text"] == "她养了一只仓鼠"
    assert "recent.json" in index["files"] and "time_indexed.db" in index["files"]


def test_the_difference_between_two_days_names_what_was_added_removed_and_reworded(tmp_path):
    run_dir = tmp_path / "run"
    root = _root(
        tmp_path,
        facts=[_fact(1, "汤圆一岁", importance=5), _fact(2, "她住在徐汇", importance=5), _fact(3, "她不喝咖啡", importance=5)],
        persona={"master": {"facts": [{"id": "p1", "text": "慢热"}]}, "neko": {"facts": []}},
    )
    snapshots.take(run_dir, root, day=1, sim_time="t1", character_name=CHARACTER, stack_running=True)
    memory = root / "memory" / CHARACTER
    _write(memory / "facts.json", [
        _fact(1, "汤圆一岁半", importance=5),      # reworded
        _fact(2, "她住在徐汇", importance=8),      # same text, another field changed
        _fact(4, "她报了普拉提", importance=5),    # new; fact_3 is gone
    ])
    _write(memory / "reflections.json", [{"id": "ref_1", "text": "她嘴硬心软", "status": "pending"}])
    _write(memory / "persona.json", {"master": {"facts": [{"id": "p1", "text": "慢热"}, {"id": "p2", "text": "爱吃辣"}]}, "neko": {"facts": []}})
    (memory / "recent.json").unlink()
    meta = snapshots.take(run_dir, root, day=2, sim_time="t2", character_name=CHARACTER, stack_running=False)
    assert meta["against_day"] == 1 and meta["stack_running"] is False and meta["resumable"] is False
    assert meta["counts"] == {"facts": 3, "reflections": 1, "persona": 2}
    assert meta["changes"] == {
        "facts": {"added": 1, "removed": 1, "changed": 2},
        "reflections": {"added": 1, "removed": 0, "changed": 0},
        "persona": {"added": 1, "removed": 0, "changed": 0},
    }
    diff = snapshots.read_diff(run_dir, 2)
    facts = diff["collections"]["facts"]
    assert facts["reworded"] == 1 and facts["reworded_entries"] == [{"id": "fact_1", "before": "汤圆一岁", "after": "汤圆一岁半"}]
    assert facts["added_entries"] == [{"id": "fact_4", "text": "她报了普拉提"}]
    assert facts["removed_entries"] == [{"id": "fact_3", "text": "她不喝咖啡"}]
    assert sorted(facts["changed_ids"]) == ["fact_1", "fact_2"]
    assert diff["collections"]["persona/master/facts"]["added"] == 1
    assert diff["files"]["removed"] == ["recent.json"] and "facts.json" in diff["files"]["changed"]
    # Only snapshots that carry a checkpoint can be resumed from.
    assert snapshots.latest_resumable(run_dir) is None
    # Any two days can be compared after the fact, and "nothing yet" is a day too.
    fresh = snapshots.diff_indexes(None, snapshots.read_index(run_dir, 2))
    assert fresh["summary"]["facts"] == {"added": 3, "removed": 0, "changed": 0}


def test_a_database_below_a_directory_with_uri_characters_in_its_name_is_copied_whole(tmp_path):
    # "#" and "?" end the path part of a URI, and "%" begins an escape: taken as they are, the
    # database opened would be another file (or a new, empty one), and the copy would be empty.
    root = _root(tmp_path / "run #2 100% sure", facts=[_fact(1, "a")])
    run_dir = root.parent
    snapshots.take(run_dir, root, day=1, sim_time="t", character_name=CHARACTER, stack_running=True)
    copy = snapshots.day_dir(run_dir, 1) / "root" / "memory" / CHARACTER / "time_indexed.db"
    database = sqlite3.connect(copy)
    try:
        assert database.execute("SELECT text FROM turns").fetchall() == [("hello",)]
    finally:
        database.close()
    # Nothing was created next to the run by a path cut short.
    assert sorted(item.name for item in tmp_path.iterdir()) == ["run #2 100% sure"]


def test_a_change_far_into_a_long_text_is_a_rewording_and_a_change_elsewhere_is_not(tmp_path):
    run_dir = tmp_path / "run"
    long_text = "她" * 500
    root = _root(tmp_path, facts=[_fact(1, long_text + "喜欢下雨天", importance=5), _fact(2, long_text, importance=5)])
    snapshots.take(run_dir, root, day=1, sim_time="t1", character_name=CHARACTER, stack_running=True)
    _write(root / "memory" / CHARACTER / "facts.json", [
        _fact(1, long_text + "讨厌下雨天", importance=5),  # the same first 400 characters, another ending
        _fact(2, long_text, importance=9),                 # the text as it was, another field
    ])
    meta = snapshots.take(run_dir, root, day=2, sim_time="t2", character_name=CHARACTER, stack_running=True)
    assert meta["changes"]["facts"] == {"added": 0, "removed": 0, "changed": 2}
    facts = snapshots.read_diff(run_dir, 2)["collections"]["facts"]
    assert facts["reworded"] == 1 and [entry["id"] for entry in facts["reworded_entries"]] == ["fact_1"]
    # What is shown of a text is its start; the comparison was made on all of it.
    # The part that is shown ends in the mark every cut in the record carries, saying how much more there was.
    assert facts["reworded_entries"][0]["after"] == long_text[: snapshots.SHOWN_TEXT_CHARS] + "...<105 more chars>"
    # An index written before the whole text was digested is still compared, on what it has.
    old = {"collections": {"facts": {"f": {"text": "甲", "digest": "1"}}}, "files": {}}
    new = {"collections": {"facts": {"f": {"text": "乙", "text_digest": "x", "digest": "2"}}}, "files": {}}
    assert snapshots.diff_indexes(old, new)["collections"]["facts"]["reworded"] == 1


def test_a_snapshot_cut_off_while_it_was_written_does_not_count_and_is_replaced(tmp_path):
    run_dir = tmp_path / "run"
    root = _root(tmp_path, facts=[_fact(1, "a")])
    half = snapshots.day_dir(run_dir, 1)
    _write(half / "root" / "memory" / CHARACTER / "facts.json", [_fact(9, "leftover")])
    _write(half / "index.json", {"collections": {}, "files": {}})
    assert snapshots.list_days(run_dir) == []  # no meta file: not a snapshot
    snapshots.take(run_dir, root, day=1, sim_time="t", character_name=CHARACTER, stack_running=True, checkpoint={"version": 1})
    assert list(snapshots.read_index(run_dir, 1)["collections"]["facts"]) == ["fact_1"]


def test_streams_are_cut_back_to_the_checkpoint_and_the_rest_is_kept_aside(tmp_path):
    record = tmp_path / "run" / "record"
    _write(record / "conversation.jsonl", b'{"seq": 1}\n{"seq": 2}\n')
    _write(record / "events.jsonl", b'{"event": "a"}\n')
    _write(record / "plan.json", b'{"sessions": []}')
    offsets = snapshots.stream_offsets(record)
    assert offsets == {"conversation.jsonl": 22, "events.jsonl": 15, "plan.json": 16}
    with (record / "conversation.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 3}\n')
    _write(record / "findings.jsonl", b'{"number": 1}\n')   # an outside reviewer's notes: kept
    _write(record / "late.jsonl", b'{"new": true}\n')       # a stream that began after the checkpoint
    _write(record / "plan.json", b'{"sessions": [1, 2, 3]}')  # a document, rewritten since
    cut = snapshots.cut_back_streams(record, offsets, keep=frozenset({"plan.json", "findings.jsonl"}))
    assert cut == {"conversation.jsonl": 11, "late.jsonl": 14}
    assert (record / "conversation.jsonl").read_bytes() == b'{"seq": 1}\n{"seq": 2}\n'
    assert (record / "discarded" / "01" / "conversation.jsonl").read_bytes() == b'{"seq": 3}\n'
    assert (record / "discarded" / "01" / "late.jsonl").is_file() and not (record / "late.jsonl").exists()
    assert (record / "plan.json").read_bytes() == b'{"sessions": [1, 2, 3]}' and (record / "findings.jsonl").is_file()
    # A second resume keeps its own cut-off tail next to the first one.
    with (record / "events.jsonl").open("ab") as handle:
        handle.write(b'{"event": "b"}\n')
    assert snapshots.cut_back_streams(record, offsets, keep=frozenset({"plan.json", "findings.jsonl"})) == {"events.jsonl": 15}
    assert (record / "discarded" / "02" / "events.jsonl").is_file()
    # A size taken while a line was being written is not where the cut goes: it goes to the start of
    # that line, or the next line written would be joined to the half one and both be unreadable.
    torn = tmp_path / "torn" / "record"
    _write(torn / "calls.jsonl", b'{"seq": 1}' + NL + b'{"seq": 2}' + NL + b'{"se')
    # What is taken down of a file like that is where its last whole line ends ...
    assert snapshots.stream_offsets(torn) == {"calls.jsonl": 22}
    # ... and a size from before that was so, in the middle of the line, is brought back to there.
    mid_line = {"calls.jsonl": 26}
    with (torn / "calls.jsonl").open("ab") as handle:
        handle.write(b'q": 3}' + NL + b'{"seq": 4}' + NL)
    assert snapshots.cut_back_streams(torn, mid_line) == {"calls.jsonl": 22}
    assert (torn / "calls.jsonl").read_bytes() == b'{"seq": 1}' + NL + b'{"seq": 2}' + NL
    assert (torn / "discarded" / "01" / "calls.jsonl").read_bytes() == b'{"seq": 3}' + NL + b'{"seq": 4}' + NL
    # The same when nothing came after the half line, and for a file that is one half line.
    _write(torn / "calls.jsonl", b'{"seq": 1}' + NL + b'{"se')
    _write(torn / "other.jsonl", b'{"se')
    assert snapshots.cut_back_streams(torn, {"calls.jsonl": 15, "other.jsonl": 4}) == {"calls.jsonl": 4, "other.jsonl": 4}
    assert (torn / "calls.jsonl").read_bytes() == b'{"seq": 1}' + NL and (torn / "other.jsonl").read_bytes() == b""
    # A file named as retired is moved whole, though the checkpoint knows it and it has not grown.
    cut = snapshots.cut_back_streams(record, offsets, keep=frozenset({"findings.jsonl"}), retire=frozenset({"plan.json"}))
    assert cut == {"plan.json": 23} and not (record / "plan.json").exists()
    assert (record / "discarded" / "03" / "plan.json").read_bytes() == b'{"sessions": [1, 2, 3]}'


def test_the_root_is_put_back_from_a_snapshot_and_the_logs_stay(tmp_path):
    run_dir = tmp_path / "run"
    root = _root(tmp_path, facts=[_fact(1, "day one")])
    snapshots.take(run_dir, root, day=1, sim_time="t", character_name=CHARACTER, stack_running=True, checkpoint={"version": 1})
    memory = root / "memory" / CHARACTER
    _write(memory / "facts.json", [_fact(1, "day one"), _fact(2, "half of day two")])
    _write(memory / "written_later.json", {"x": 1})
    with (root / "logs" / "memory.log").open("ab") as handle:
        handle.write(b"a line of day two\n")
    restored = snapshots.restore_root(run_dir, root, 1)
    assert restored["files"] >= 5
    assert json.loads((memory / "facts.json").read_bytes()) == [_fact(1, "day one")]
    assert not (memory / "written_later.json").exists()
    assert b"a line of day two" in (root / "logs" / "memory.log").read_bytes()
    with pytest.raises(snapshots.SnapshotError, match="has no data root"):
        snapshots.restore_root(run_dir, root, 7)
    with pytest.raises(snapshots.SnapshotError, match="not inside the run directory"):
        snapshots.restore_root(run_dir, tmp_path / "elsewhere", 1)


def test_collections_are_found_inside_the_shapes_memory_files_have(tmp_path):
    directory = tmp_path / "memory"
    _write(directory / "pinned_facts.json", {"version": 1, "facts": [{"id": "pin_1", "text": "生日是五月"}], "history": []})
    _write(directory / "shared_experiences.json", {"experiences": [{"id": "exp_1", "title": "一起看了电影"}]})
    _write(directory / "cursors.json", {"a": 1})
    _write(directory / "broken.json", b"{not json")
    _write(directory / "notes" / "inner.json", [{"id": "n1", "text": "嵌套目录里的"}])
    # A copy the product kept of an earlier state is a file of the snapshot, not memory to count.
    _write(directory / "backups" / "legacy-dedup-20270301" / "persona.json", {"master": {"facts": [{"id": "old", "text": "旧的"}]}})
    index = snapshots.memory_index(directory)
    assert "backups/legacy-dedup-20270301/persona.json" in index["files"]
    assert set(index["collections"]) == {"pinned_facts/facts", "shared_experiences/experiences", "notes/inner"}
    assert index["collections"]["shared_experiences/experiences"]["exp_1"]["text"] == "一起看了电影"
    assert snapshots.collection_counts(index) == {
        "facts": 0, "reflections": 0, "persona": 0, "pinned_facts/facts": 1, "shared_experiences/experiences": 1, "notes/inner": 1,
    }
    assert {"broken.json", "cursors.json", "notes/inner.json"} <= set(index["files"])
    assert snapshots.memory_index(tmp_path / "absent") == {"collections": {}, "files": {}}
