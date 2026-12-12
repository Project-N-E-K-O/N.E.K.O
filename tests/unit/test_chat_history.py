# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for read-only chat history browsing service and router."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.chat_history.store import HistoryUnavailable, browse


@pytest.fixture
def archive(tmp_path):
    """Build a read-only SQLite chat archive fixture with 66 rows across two days."""
    directory = tmp_path / "Alice"
    directory.mkdir()
    with closing(sqlite3.connect(directory / "time_indexed.db")) as db, db:
        db.execute(
            "CREATE TABLE time_indexed_original"
            "(id INTEGER PRIMARY KEY, session_id TEXT, message TEXT, timestamp TEXT)"
        )
        for i in range(1, 67):
            data = {
                "type": "human" if i % 2 else "ai",
                "data": {"content": f"Hello 音乐 {i}", "metadata": {}},
            }
            if i == 15:
                data["data"]["metadata"]["subject_id"] = "private-other"
            db.execute(
                "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
                (
                    i,
                    "one" if i < 40 else "two",
                    json.dumps(data),
                    "2026-11-01 12:00:00" if i < 40 else "2026-11-02 13:00:00",
                ),
            )
    return tmp_path


def test_pages_no_gaps_or_duplicates(archive):
    ids, cursor = [], 0
    while True:
        page = browse(archive, "Alice", cursor=cursor, limit=7)
        ids.extend(m["id"] for m in page["messages"])
        if not page["nextCursor"]:
            break
        cursor = page["nextCursor"]
    assert ids == [i for i in range(66, 0, -1) if i != 15]


def test_filters_literal_search_and_date(archive):
    page = browse(
        archive,
        "Alice",
        day="2026-11-01",
        query="HELLO 音乐",
        role="user",
        order="asc",
        limit=100,
    )
    assert [m["id"] for m in page["messages"]] == [
        i for i in range(1, 40, 2) if i != 15
    ]
    assert not browse(archive, "Alice", query="%")["messages"]
    assert not browse(archive, "Alice", query="' OR 1=1 --")["messages"]


def test_casefold_match_spans_cover_unicode_expansion_and_emoji(archive):
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [
                (
                    200,
                    "de-sess",
                    json.dumps(
                        {
                            "type": "human",
                            "data": {"content": "😀 Straße und straße", "metadata": {}},
                        }
                    ),
                    "2026-11-05 10:00:00",
                ),
                (
                    201,
                    "de-sess",
                    json.dumps(
                        {
                            "type": "ai",
                            "data": {"content": "Ohne Treffer", "metadata": {}},
                        }
                    ),
                    "2026-11-05 10:01:00",
                ),
            ],
        )

    hit_page = browse(archive, "Alice", query="STRASSE")
    assert len(hit_page["messages"]) == 1
    hit = hit_page["messages"][0]
    assert hit["id"] == 200
    assert [hit["text"][s:e] for s, e in hit["matches"]] == ["Straße", "straße"]

    # Repeated 's' inside expanded 'ß' merges into a single non-overlapping span.
    s_page = browse(archive, "Alice", day="2026-11-05", query="s")
    assert len(s_page["messages"]) == 1
    assert [s_page["messages"][0]["text"][s:e] for s, e in s_page["messages"][0]["matches"]] == [
        "S",
        "ß",
        "s",
        "ß",
    ]

    # Context view also carries casefold spans when query is supplied.
    ctx_page = browse(archive, "Alice", anchor=200, query="STRASSE")
    by_id = {m["id"]: m for m in ctx_page["messages"]}
    assert [by_id[200]["text"][s:e] for s, e in by_id[200]["matches"]] == [
        "Straße",
        "straße",
    ]
    assert by_id[201]["matches"] == []


def test_context_is_session_scoped(archive):
    page = browse(archive, "Alice", anchor=39)
    assert page["messages"][-1]["id"] == 39
    assert 15 not in [m["id"] for m in page["messages"]]
    with pytest.raises(LookupError):
        browse(archive, "Alice", anchor=15)


@pytest.mark.parametrize("anchor", [67, 15000, 30066])
def test_sparse_session_context_has_bounded_reads_without_migrating_archive(
    archive, monkeypatch, anchor
):
    path = archive / "Alice" / "time_indexed.db"
    payload = json.dumps({"type": "human", "data": {"content": "Saved conversation"}})
    base_time = datetime(2026, 11, 3, 0, 0, 0)
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [
                (
                    i,
                    f"session-{(i - 1) // 2}",
                    payload,
                    (base_time + timedelta(hours=(i - 67) // 2)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                )
                for i in range(67, 30067)
            ],
        )
    before = path.read_bytes()
    connections = []

    class CountedConnection(sqlite3.Connection):
        steps = 0
        closed = False

        def set_progress_handler(self, callback, interval):
            def counted():
                self.steps += 1
                return callback()

            super().set_progress_handler(counted, interval)

        def close(self):
            self.closed = True
            return super().close()

    connect = sqlite3.connect

    def counted_connect(database, **kwargs):
        assert database.endswith("?mode=ro") and kwargs["uri"] is True
        db = connect(database, **kwargs, factory=CountedConnection)
        connections.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", counted_connect)

    page = browse(archive, "Alice", anchor=anchor)

    first = (anchor - 1) // 2 * 2 + 1
    assert [row["id"] for row in page["messages"]] == [first, first + 1]
    assert page["scanned"] <= 4 and page["nextCursor"] is None
    assert sum(db.steps for db in connections) < 30
    assert all(db.closed for db in connections)
    assert path.read_bytes() == before


def test_context_spans_per_turn_uuids_within_same_sitting_and_stops_at_gap(archive):
    """Context groups adjacent turns across per-turn UUID session_ids within a 30-min sitting."""
    base = datetime(2026, 11, 10, 20, 0, 0)
    rows = [
        # Earlier sitting (> 30 min before the main sitting)
        (
            300,
            "uuid-earlier",
            json.dumps({"type": "human", "data": {"content": "earlier sitting", "metadata": {}}}),
            (base - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
        ),
    ]
    # 10 consecutive turns (20 messages), each turn carrying its own distinct UUID session_id.
    row_id = 301
    for turn in range(10):
        turn_ts = (base + timedelta(minutes=turn * 2)).strftime("%Y-%m-%d %H:%M:%S")
        turn_uuid = f"uuid-turn-{turn}"
        rows.append(
            (
                row_id,
                turn_uuid,
                json.dumps(
                    {
                        "type": "human",
                        "data": {"content": f"user turn {turn}", "metadata": {}},
                    }
                ),
                turn_ts,
            )
        )
        rows.append(
            (
                row_id + 1,
                turn_uuid,
                json.dumps(
                    {
                        "type": "ai",
                        "data": {"content": f"ai turn {turn}", "metadata": {}},
                    }
                ),
                turn_ts,
            )
        )
        row_id += 2
    # Later sitting (> 30 min after the main sitting)
    rows.append(
        (
            row_id,
            "uuid-later",
            json.dumps({"type": "human", "data": {"content": "later sitting", "metadata": {}}}),
            (base + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S"),
        )
    )

    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany("INSERT INTO time_indexed_original VALUES(?,?,?,?)", rows)

    # Anchor at turn 5 user message (id=311): sees turns before and after across distinct UUIDs.
    ctx = browse(archive, "Alice", anchor=311)
    ctx_ids = [m["id"] for m in ctx["messages"]]
    assert ctx_ids == list(range(301, 321))
    assert 300 not in ctx_ids
    assert row_id not in ctx_ids


def test_context_groups_mixed_timezone_offset_and_local_naive_rows(archive):
    """Offset-aware imported rows and local naive rows compare as UTC instants."""
    local_anchor = datetime(2026, 11, 15, 20, 0, 0)
    local_aware = local_anchor.astimezone()
    local_offset = local_aware.utcoffset() or timedelta(0)
    # Shift by 6 hours from the host's local timezone so naive wall-clock comparison
    # would falsely exceed the 30-minute sitting gap on both UTC and non-UTC runners.
    foreign_tz = timezone(local_offset - timedelta(hours=6))
    five_min_before_foreign = (
        (local_aware - timedelta(minutes=5)).astimezone(foreign_tz).isoformat()
    )
    two_hours_before_foreign = (
        (local_aware - timedelta(hours=2)).astimezone(foreign_tz).isoformat()
    )

    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [
                (
                    500,
                    "tz-s0",
                    json.dumps({"type": "human", "data": {"content": "two hours earlier", "metadata": {}}}),
                    two_hours_before_foreign,
                ),
                (
                    501,
                    "tz-s1",
                    json.dumps({"type": "human", "data": {"content": "five minutes earlier imported", "metadata": {}}}),
                    five_min_before_foreign,
                ),
                (
                    502,
                    "tz-s2",
                    json.dumps({"type": "ai", "data": {"content": "local naive reply", "metadata": {}}}),
                    local_anchor.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            ],
        )

    ctx = browse(archive, "Alice", anchor=502)
    assert [m["id"] for m in ctx["messages"]] == [501, 502]


def test_context_preserves_offset_aware_instants_across_dst_fallback(archive):
    """Offset-aware rows keep absolute UTC instants so DST fall-back gaps stay exact."""
    from services.chat_history.store import _parse_timestamp

    # 2026-11-01 America/New_York fall-back transition:
    # - 01:50-04:00 -> 01:10-05:00 is 20 minutes apart (same sitting), not 40.
    # - 01:10-04:00 -> 01:20-05:00 is 70 minutes apart (new sitting), not 10.
    t_0110_edt = "2026-11-01T01:10:00-04:00"
    t_0150_edt = "2026-11-01T01:50:00-04:00"
    t_0110_est = "2026-11-01T01:10:00-05:00"
    t_0120_est = "2026-11-01T01:20:00-05:00"

    assert _parse_timestamp(t_0150_edt) == datetime(2026, 11, 1, 5, 50, tzinfo=timezone.utc)
    assert _parse_timestamp(t_0110_est) == datetime(2026, 11, 1, 6, 10, tzinfo=timezone.utc)
    assert _parse_timestamp("0001-01-01T00:00:00+14:00") is None

    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [
                # Pair 1: 20 minutes apart across fall-back -> must group together.
                (600, "dst-a", json.dumps({"type": "human", "data": {"content": "before fallback", "metadata": {}}}), t_0150_edt),
                (601, "dst-b", json.dumps({"type": "ai", "data": {"content": "after fallback", "metadata": {}}}), t_0110_est),
                # Pair 2: 70 minutes apart across fall-back -> must split.
                (610, "dst-c", json.dumps({"type": "human", "data": {"content": "earlier edt", "metadata": {}}}), t_0110_edt),
                (611, "dst-d", json.dumps({"type": "ai", "data": {"content": "later est", "metadata": {}}}), t_0120_est),
            ],
        )

    ctx_same = browse(archive, "Alice", anchor=601)
    assert [m["id"] for m in ctx_same["messages"]] == [600, 601]

    ctx_split = browse(archive, "Alice", anchor=611)
    assert [m["id"] for m in ctx_split["messages"]] == [611]


def test_empty_database_without_table_reports_unavailable_gracefully(archive):
    empty_dir = archive / "EmptyDb"
    empty_dir.mkdir()
    with closing(sqlite3.connect(empty_dir / "time_indexed.db")) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")

    page = browse(archive, "EmptyDb")
    assert page == {"messages": [], "nextCursor": None, "scanned": 0, "available": False}
    with pytest.raises(LookupError):
        browse(archive, "EmptyDb", anchor=1)


def test_context_does_not_bridge_distant_rows_with_the_same_session_id(archive):
    payload = json.dumps({"type": "human", "data": {"content": "Distant turn"}})
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.execute(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            (5000, "one", payload, "2026-11-03"),
        )

    assert 5000 not in [
        row["id"] for row in browse(archive, "Alice", anchor=39)["messages"]
    ]
    assert [row["id"] for row in browse(archive, "Alice", anchor=5000)["messages"]] == [
        5000
    ]


def test_missing_corrupt_and_paths(archive):
    assert browse(archive, "Missing")["available"] is False
    for name in ("../Alice", ".", "..", "/Alice", "Alice\\sub"):
        with pytest.raises(ValueError):
            browse(archive, name)
    (archive / "Alias").symlink_to(archive / "Alice")
    with pytest.raises(ValueError):
        browse(archive, "Alias")
    (archive / "Alice" / "time_indexed.db").write_bytes(b"invalid")
    with pytest.raises(HistoryUnavailable):
        browse(archive, "Alice")


def test_scan_budget_can_continue(archive):
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [(i, "one", "{}", "2026-11-03") for i in range(67, 5100)],
        )
    first = browse(archive, "Alice", query="Hello")
    assert first["messages"] == [] and first["nextCursor"]
    assert browse(archive, "Alice", cursor=first["nextCursor"], query="Hello")[
        "messages"
    ]


def test_date_cursor_uses_index_and_closes_connections(archive, monkeypatch):
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.execute(
            "CREATE INDEX idx_time_indexed_original_timestamp "
            "ON time_indexed_original(timestamp)"
        )
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [(i, "one", "{}", "2026-11-03") for i in range(67, 20067)],
        )
    connections = []

    class TrackedConnection(sqlite3.Connection):
        closed = False
        steps = 0

        def set_progress_handler(self, callback, interval):
            def tracked():
                self.steps += 1
                return callback()

            return super().set_progress_handler(tracked, interval)

        def close(self):
            self.closed = True
            return super().close()

    connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        connection = connect(*args, **kwargs, factory=TrackedConnection)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    ids, cursor = [], 0
    while True:
        page = browse(archive, "Alice", day="2026-11-01", cursor=cursor, limit=7)
        ids.extend(m["id"] for m in page["messages"])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert ids == [i for i in range(39, 0, -1) if i != 15]
    assert not browse(archive, "Alice", day="2025-01-01")["messages"]
    assert not browse(archive, "Alice", day="9999-12-31")["messages"]
    with pytest.raises(LookupError):
        browse(archive, "Alice", anchor=15)
    assert all(c.closed for c in connections)
    # No scan of the 20,000 unrelated rows.
    assert sum(c.steps for c in connections) < 50


def test_deeply_nested_json_does_not_block_following_rows(archive):
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.execute(
            "UPDATE time_indexed_original SET message=? WHERE id=66",
            ("[" * 2000 + "0" + "]" * 2000,),
        )
    assert browse(archive, "Alice", limit=1)["messages"][0]["id"] == 65


def test_over_256k_multimodal_and_long_text_messages_decode_cleanly(archive):
    from services.chat_history import store

    large_b64 = "A" * (store._MAX_MESSAGE_CHARS + 10_000)
    long_text = "x" * (store._MAX_MESSAGE_CHARS + 500)
    multimodal_envelope = json.dumps(
        {
            "type": "human",
            "data": {
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{large_b64}"}},
                    {"type": "text", "text": "看看这张大图"},
                ],
                "metadata": {},
            },
        }
    )
    long_text_envelope = json.dumps(
        {
            "type": "human",
            "data": {"content": long_text, "metadata": {}},
        }
    )
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.executemany(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            [
                (400, "mm-s1", multimodal_envelope, "2026-11-12 10:00:00"),
                (401, "mm-s2", long_text_envelope, "2026-11-12 10:01:00"),
            ],
        )

    # Multimodal row with >256KB image payload still decodes, searches, and resolves context.
    found = browse(archive, "Alice", query="看看这张大图")
    assert [m["id"] for m in found["messages"]] == [400]
    assert found["messages"][0]["text"] == "看看这张大图"

    ctx = browse(archive, "Alice", anchor=400)
    assert [m["id"] for m in ctx["messages"]] == [400, 401]
    assert len(ctx["messages"][1]["text"]) == store._MAX_MESSAGE_CHARS


def test_non_private_system_and_theater_rows_are_excluded(archive):
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        rows = [
            (
                100,
                "three",
                json.dumps(
                    {
                        "type": "human",
                        "data": {
                            "content": "theater line",
                            "metadata": {"source": "theater_numeric_v2"},
                        },
                    }
                ),
                "2026-11-04 10:00:00",
            ),
            (
                101,
                "three",
                json.dumps(
                    {
                        "type": "human",
                        "data": {
                            "content": "system prompt line",
                            "metadata": {"chat_original_source": {"origin": "system"}},
                        },
                    }
                ),
                "2026-11-04 10:01:00",
            ),
            (
                102,
                "three",
                json.dumps(
                    {
                        "type": "ai",
                        "data": {
                            "content": "avatar drop note",
                            "metadata": {"sources": ["avatar-drop"]},
                        },
                    }
                ),
                "2026-11-04 10:02:00",
            ),
            (
                103,
                "three",
                json.dumps(
                    {
                        "type": "human",
                        "data": {
                            "content": "[20261104 Wed 10:03] visible private line",
                            "metadata": {"scope": "private-chat"},
                        },
                    }
                ),
                "2026-11-04 10:03:00",
            ),
        ]
        db.executemany("INSERT INTO time_indexed_original VALUES(?,?,?,?)", rows)

    page = browse(archive, "Alice", day="2026-11-04")
    assert [(m["id"], m["text"]) for m in page["messages"]] == [
        (103, "visible private line")
    ]


@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize("visible_length", ["7", "0", None, "-1", "99999999999999"])
def test_assistant_hidden_notes_never_display_or_match(archive, blocks, visible_length):
    content = "visible HIDDEN_NOTE"
    data = {
        "content": [{"type": "text", "text": content}] if blocks else content,
        "additional_kwargs": {"anti_repeat_visible_text_length": visible_length},
    }
    with closing(sqlite3.connect(archive / "Alice" / "time_indexed.db")) as db, db:
        db.execute(
            "UPDATE time_indexed_original SET message=? WHERE id=66",
            (json.dumps({"type": "ai", "data": data}),),
        )
    assert not browse(archive, "Alice", query="HIDDEN_NOTE")["messages"]
    context = browse(archive, "Alice", anchor=65)["messages"]
    entry = next((entry for entry in context if entry["id"] == 66), None)
    assert (entry["text"] if entry else None) == (
        "visible" if visible_length == "7" else None
    )


def test_sqlite_deadline_returns_progress_without_skipping_rows(archive, monkeypatch):
    from services.chat_history import store

    clock = [0.0]
    original_message, original_connect = store.message, sqlite3.connect

    def slow_message(row):
        clock[0] += 1.1
        return original_message(row)

    class EveryStep(sqlite3.Connection):
        def set_progress_handler(self, callback, interval):
            super().set_progress_handler(callback, 1)

    monkeypatch.setattr(store, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(store, "message", slow_message)
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **kw: original_connect(*a, **kw, factory=EveryStep)
    )
    ids, cursor = [], 0
    while True:
        page = browse(archive, "Alice", cursor=cursor)
        ids.extend(entry["id"] for entry in page["messages"])
        if page["nextCursor"] is None:
            break
        assert page["scanned"] > 0
        assert page["nextCursor"] != cursor
        cursor = page["nextCursor"]
    expected = [i for i in range(66, 0, -1) if i != 15]
    assert ids == expected


def test_deadline_before_any_row_still_reports_unavailable(archive, monkeypatch):
    from services.chat_history import store

    ticks = iter([0, 3])
    connect = sqlite3.connect

    class EveryStep(sqlite3.Connection):
        def set_progress_handler(self, callback, interval):
            super().set_progress_handler(callback, 1)

    monkeypatch.setattr(
        store, "time", SimpleNamespace(monotonic=lambda: next(ticks, 3))
    )
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=EveryStep)
    )
    with pytest.raises(HistoryUnavailable):
        browse(archive, "Alice")


def test_router_validation_access_and_recent_character_discovery(archive, monkeypatch):
    from main_routers import chat_history_router as module

    # Also seed a character present only via memory/<name>/recent.json (as listed in memory browser).
    bob_dir = archive / "Bob"
    bob_dir.mkdir()
    (bob_dir / "recent.json").write_text("[]", encoding="utf-8")

    # Seed an archive-only character with time_indexed.db and NO recent.json or characters.json entry.
    carol_dir = archive / "Carol"
    carol_dir.mkdir()
    with closing(sqlite3.connect(carol_dir / "time_indexed.db")) as db, db:
        db.execute(
            "CREATE TABLE time_indexed_original"
            "(id INTEGER PRIMARY KEY, session_id TEXT, message TEXT, timestamp TEXT)"
        )
        db.execute(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            (
                1,
                "carol-s1",
                json.dumps({"type": "human", "data": {"content": "Carol archive only", "metadata": {}}}),
                "2026-11-06 08:00:00",
            ),
        )
    # Symlinked directory in memory root must not be listed or readable.
    (archive / "AliasDir").symlink_to(archive / "Alice")

    class Config:
        memory_dir = archive

        async def aload_characters(self):
            return {"猫娘": {"Alice": {}}}

    monkeypatch.setattr(module, "get_config_manager", lambda: Config())
    app = FastAPI()
    app.include_router(module.router)

    with TestClient(app) as client:
        resp_chars = client.get("/api/chat-history/characters")
        assert resp_chars.status_code == 200
        assert resp_chars.headers.get("cache-control") == "no-store"
        assert resp_chars.json() == {"characters": ["Alice", "Bob", "Carol"]}

        assert (
            client.get("/api/chat-history/messages?character=Alice&limit=0").status_code
            == 422
        )
        assert (
            client.get("/api/chat-history/messages?character=Alice&day=oops").status_code
            == 422
        )
        # SQLite signed int64 bounds: 2^63 overflows sqlite3 binding and must return 422.
        assert (
            client.get(
                "/api/chat-history/messages?character=Alice&cursor=9223372036854775808"
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/chat-history/messages?character=Alice&anchor=9223372036854775808"
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/chat-history/messages?character=Alice&cursor=9223372036854775807"
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/chat-history/messages?character=Alice&anchor=9223372036854775807"
            ).status_code
            == 404
        )
        assert (
            client.get("/api/chat-history/messages?character=Other").status_code == 404
        )
        assert (
            client.get("/api/chat-history/messages?character=AliasDir").status_code
            == 404
        )
        assert (
            client.get("/api/chat-history/messages?character=Alice&anchor=15").status_code
            == 404
        )
        ok_alice = client.get("/api/chat-history/messages?character=Alice&q=音乐")
        assert ok_alice.status_code == 200
        assert ok_alice.json()["messages"]
        assert "recordId" not in ok_alice.json()["messages"][0]

        ok_carol = client.get("/api/chat-history/messages?character=Carol")
        assert ok_carol.status_code == 200
        assert [m["text"] for m in ok_carol.json()["messages"]] == ["Carol archive only"]

        ok_bob = client.get("/api/chat-history/messages?character=Bob")
        assert ok_bob.status_code == 200
        assert ok_bob.json() == {
            "messages": [],
            "nextCursor": None,
            "scanned": 0,
            "available": False,
        }

        # Cross-site browser requests are rejected with 403.
        cross_site = client.get(
            "/api/chat-history/characters",
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert cross_site.status_code == 403

    # Non-local clients without instance identity are rejected with 403.
    with TestClient(app, client=("203.0.113.10", 54321)) as remote_client:
        assert remote_client.get("/api/chat-history/characters").status_code == 403


def test_router_tolerates_oserror_during_recent_file_discovery(archive, monkeypatch):
    from main_routers import chat_history_router as module
    from main_routers.memory_router import paths as memory_paths

    class Config:
        memory_dir = archive

        async def aload_characters(self):
            return {"猫娘": {"Alice": {}}}

    def fail_iter_recent(_root):
        raise PermissionError("unreadable recent directory")

    monkeypatch.setattr(module, "get_config_manager", lambda: Config())
    monkeypatch.setattr(memory_paths, "iter_recent_memory_files", fail_iter_recent)
    app = FastAPI()
    app.include_router(module.router)

    with TestClient(app) as client:
        resp_chars = client.get("/api/chat-history/characters")
        assert resp_chars.status_code == 200
        assert resp_chars.json() == {"characters": ["Alice"]}

        resp_msgs = client.get("/api/chat-history/messages?character=Alice&limit=5")
        assert resp_msgs.status_code == 200
        assert len(resp_msgs.json()["messages"]) == 5
