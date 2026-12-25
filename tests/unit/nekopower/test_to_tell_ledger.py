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

"""What is to be said to a task agent, as the ledger keeps it (``to_tell``), and how an earlier ledger is given it."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from nekopower.host.ledger import Ledger


@pytest.fixture
async def ledger(tmp_path):
    opened = Ledger(tmp_path / "ledger.db")
    await opened.open()
    yield opened
    await opened.close()


async def _commission(ledger: Ledger, title: str = "sort the photos", **more: Any) -> Any:
    made, _new = await ledger.create(
        lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", **more
    )
    made, _session = await ledger.give_session(made.id, kind="single", name=title, duty=title)
    return made


def _rows(path: Path, *columns: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT {', '.join(columns)} FROM to_tell ORDER BY id").fetchall()
    finally:
        conn.close()


async def test_a_sentence_is_on_record_with_the_event_that_shows_it_and_leaves_waiting_once(ledger):
    commission = await _commission(ledger)
    first = await ledger.to_tell_add(commission.id, "said", "use blue", noted=("told", {"text": "use blue"}))
    second = await ledger.to_tell_add(commission.id, "child", "the drafts are listed", tainted=True)

    [event] = [item for item in await ledger.events(commission.id) if item.type == "told"]
    assert (first.event_seq, second.event_seq, first.id < second.id) == (event.seq, None, True)
    assert [(item.text, item.tainted, item.state) for item in await ledger.to_tell_waiting(commission.id)] == [
        ("use blue", False, "waiting"), ("the drafts are listed", True, "waiting"),
    ]

    await ledger.to_tell_settle({first.id: ("taken", "", "s1"), second.id: ("acted", "", "s1")})
    # Whatever is said of them afterwards, they stay as they were settled.
    await ledger.to_tell_settle({first.id: ("void", "stopped", None), second.id: ("taken", "", "s2")})

    assert await ledger.to_tell_waiting(commission.id) == []
    # What a task agent handed back is in the conversation of the one that has it: not kept a second time.
    assert _rows(ledger.path, "text", "state", "session_id") == [("use blue", "taken", "s1"), ("", "acted", "s1")]
    with pytest.raises(ValueError):
        await ledger.to_tell_settle({first.id: ("waiting", "", None)})


async def test_what_was_said_goes_with_a_commission_that_is_over_and_stays_with_one_that_is_stuck(ledger):
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue")

    await ledger.transition(commission.id, "failed", reason="the model cannot be reached")
    assert [item.text for item in await ledger.to_tell_waiting(commission.id)] == ["use blue"]
    await ledger.to_tell_add(commission.id, "said", "go on")
    await ledger.transition(commission.id, "queued", reason="taken up again")
    await ledger.transition(commission.id, "cancelled", reason="the user stopped it")

    assert await ledger.to_tell_waiting(commission.id) == []
    assert {row[0] for row in _rows(ledger.path, "state")} == {"void"}
    # And nothing is taken for one that is over: not the row, nor the event a page would show.
    before = len(await ledger.events(commission.id))
    assert await ledger.to_tell_add(commission.id, "said", "one more", noted=("told", {"text": "one more"})) is None
    assert len(await ledger.events(commission.id)) == before


async def test_what_was_said_waits_through_the_end_of_the_process(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = Ledger(path)
    commission = await _commission(ledger)
    await ledger.transition(commission.id, "working")
    await ledger.to_tell_add(commission.id, "said", "use blue")
    await ledger.close()

    again = Ledger(path)
    try:
        assert (await again.get(commission.id)).status == "failed"
        assert [item.text for item in await again.to_tell_waiting(commission.id)] == ["use blue"]
    finally:
        await again.close()


async def _ledger_of_24(path: Path) -> dict[str, Any]:
    """Leave a ledger as version 24 kept it, with commissions something was said to; returns them by name.

    Version 25 adds one table and changes no other: without that table it is a ledger of 24.
    """
    ledger = Ledger(path)
    made: dict[str, Any] = {}
    # (Its session was given its work.)
    stuck = made["stuck"] = await _commission(ledger, "stuck")
    await ledger.append_event(stuck.id, "opened", {"session_id": stuck.session_id})
    await ledger.append_event(stuck.id, "told", {"text": "use blue"})
    await ledger.append_event(stuck.id, "told", {"text": "the build is stale", "human": False})
    await ledger.append_event(stuck.id, "answered", {"text": "the second one"})
    await ledger.append_event(stuck.id, "told", {"text": "  "})
    await ledger.transition(stuck.id, "blocked", reason="it needs a key")
    # Never had a place: its session heard nothing.
    waiting = made["waiting"] = await _commission(ledger, "waiting")
    await ledger.append_event(waiting.id, "told", {"text": "in the attic folder", "queued": True})
    # Opened in a copy of its session, and moved to the session itself since.
    moved = made["moved"] = await _commission(ledger, "moved")
    await ledger.append_event(moved.id, "opened", {"session_id": "the-copy"})
    await ledger.append_event(moved.id, "told", {"text": "keep the logo"})
    await ledger.transition(moved.id, "failed", reason="out of quota")
    over = made["over"] = await _commission(ledger, "over")
    await ledger.append_event(over.id, "told", {"text": "thanks"})
    await ledger.transition(over.id, "working")
    await ledger.transition(over.id, "done")
    await ledger.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE to_tell")
    conn.execute("PRAGMA user_version=24")
    conn.commit()
    conn.close()
    return made


_FILLED = [
    ("stuck", "said", "use blue", "taken"),
    ("stuck", "note", "the build is stale", "taken"),
    ("stuck", "answer", "the second one", "taken"),
    ("waiting", "said", "in the attic folder", "waiting"),
    ("moved", "said", "keep the logo", "waiting"),
]


def _filled(path: Path, made: dict[str, Any]) -> list[tuple[Any, ...]]:
    names = {item.id: name for name, item in made.items()}
    found = [(names[row[0]], *row[1:]) for row in _rows(path, "commission_id", "kind", "text", "state")]
    order = list(made)
    return sorted(found, key=lambda row: order.index(row[0]))


async def test_what_was_said_in_an_earlier_ledger_is_given_its_rows(tmp_path):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)

    ledger = Ledger(path)
    await ledger.open()
    try:
        assert _filled(path, made) == _FILLED
        # Where it was taken is on record too, and which event showed it.
        [(session_id, seq)] = [
            row[1:] for row in _rows(path, "text", "session_id", "event_seq") if row[0] == "the second one"
        ]
        [answered] = [item.seq for item in await ledger.events(made["stuck"].id) if item.type == "answered"]
        assert (session_id, seq) == (made["stuck"].session_id, answered)
        # One that was queued as that build ended is failed by this one, and is told it once it is taken up again.
        assert (await ledger.get(made["waiting"].id)).status == "failed"
        assert [item.text for item in await ledger.to_tell_waiting(made["waiting"].id)] == ["in the attic folder"]
    finally:
        await ledger.close()

    # Opened again, nothing is given a second time.
    again = Ledger(path)
    await again.open()
    await again.close()
    assert _filled(path, made) == _FILLED


async def test_an_upgrade_that_is_cut_off_is_made_again(tmp_path, monkeypatch):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)
    write, written = Ledger._to_tell, []

    def cut_off(self: Any, *args: Any, **values: Any) -> Any:
        if len(written) == 2:
            raise OSError("the disk is full")
        written.append(1)
        return write(self, *args, **values)

    with monkeypatch.context() as patched:
        patched.setattr(Ledger, "_to_tell", cut_off)
        with pytest.raises(OSError):
            await Ledger(path).open()
    conn = sqlite3.connect(path)
    try:
        # None of it is there, and it is an earlier ledger yet.
        assert conn.execute("SELECT COUNT(*) FROM to_tell").fetchone()[0] == 0
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 24
    finally:
        conn.close()

    ledger = Ledger(path)
    await ledger.open()
    await ledger.close()
    assert _filled(path, made) == _FILLED


async def test_a_ledger_that_went_back_to_the_earlier_build_is_given_what_was_said_there(tmp_path):
    path = tmp_path / "ledger.db"
    made = await _ledger_of_24(path)
    ledger = Ledger(path)
    await ledger.open()
    await ledger.to_tell_add(made["stuck"].id, "said", "one more thing", noted=("told", {"text": "one more thing"}))
    await ledger.close()

    # The earlier build knows nothing of the table, leaves it as it is and writes its own version.
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version=24")
    for seq, text in ((90, "said to the earlier build"),):
        conn.execute(
            "INSERT INTO events (commission_id, seq, ts, type, payload) VALUES (?, ?, 5.0, 'told', ?)",
            (made["stuck"].id, seq, f'{{"text": "{text}"}}'),
        )
    conn.execute("UPDATE commissions SET status = 'done' WHERE id = ?", (made["waiting"].id,))
    conn.commit()
    conn.close()

    again = Ledger(path)
    await again.open()
    await again.close()
    assert _filled(path, made) == [
        *_FILLED[:3],
        # That build was not told of it: it waits yet.
        ("stuck", "said", "one more thing", "waiting"),
        ("stuck", "said", "said to the earlier build", "taken"),
        # Over by then.
        ("waiting", "said", "in the attic folder", "void"),
        _FILLED[4],
    ]
