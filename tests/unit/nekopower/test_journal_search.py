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

"""Words looked for in what was said (``nekopower.host.journal.search``), over the ledger of a real host."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from typing import Any

import pytest

from nekopower.host.journal import listing, search
from nekopower.host.journal.entries import normalize
from nekopower.host.journal.reader import facts_of, rows_of
from nekopower.host.journal.search import Sought, texts_of
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, think, usage
from tests.unit.nekopower.test_host_board import _child, _done, _lead, _working
from tests.unit.nekopower.test_host_dsh_wiring import _dispatch, _report, hosts  # noqa: F401
from tests.unit.nekopower.test_session_journal import _builtin, _over


@pytest.fixture
def host(hosts, tmp_path):  # noqa: F811
    return _builtin(hosts, tmp_path, ScriptedLLM([]))


async def opened(host: Any, name: str) -> str:
    return (await host.open_session("Lan", name))["session_id"]


async def talked(host: Any, session: str, asked: str, *events: tuple[str, dict[str, Any]]) -> str:
    """A commission the user gave a session, and what is on record of it."""
    commission, _made = await host.ledger.create(
        lanlan_name="Lan", title=asked[:20], dispatch_text=asked, user_text=asked, source="console", route="task_agent", session_id=session,
    )
    await host.ledger.append_events(commission.id, [("turn_start", {}), *events])
    return commission.id


def text(words: str) -> tuple[str, dict[str, Any]]:
    return "text", {"text": words}


async def where(host: Any, words: str, **more: Any) -> list[tuple[str, str]]:
    """The names of the sessions it is found in, with what was found first there."""
    answer = await host.search_journals(words, **more)
    assert answer["whole"] is True
    return [
        (each["who"]["name"], "".join(piece["text"] for piece in each["places"][0]["pieces"] if piece["found"]))
        for each in answer["found"]
    ]


async def test_what_was_said_is_found_where_the_journal_has_it_and_nothing_else_is(hosts, tmp_path):  # noqa: F811
    host = _builtin(hosts, tmp_path, ScriptedLLM([
        [think("plum thought"), say("I look for the pears."), call("glob", {"pattern": "plum*.md"}), usage(100), finish("tool_calls")],
        _report("ready", "no medlar was there"), _report("ready", "no quince was there"),
        [say("I am through."), *_report("ready", "no sorb was there")], [say("There are no figs."), *_report("ready", "There are no figs.")],
    ]))
    done = await _over(host, await _dispatch(host, "count the apples"))
    entries = {entry["type"]: entry for entry in (await host.journal.page(done.session_id, before=None, limit=80))["entries"]}
    # What it said before is no answer: what it reported then is what it said.
    for words, kind in (("apples", "brief"), ("pears", "reply"), ("medlar", "report")):
        (found,) = (await host.search_journals(words))["found"]
        (place,) = found["places"]
        assert (found["session"], found["total"], found["who"]["id"], found["theirs"]) == (done.session_id, 1, done.session_id, None)
        assert {name: place[name] for name in ("commission", "entry", "turn", "cursor", "at")} == {
            "commission": done.id, "entry": entries[kind]["id"], **{name: entries[kind][name] for name in ("turn", "cursor", "at")},
        }
        assert place["what"] == {"report": "reply"}.get(kind, kind)
    # Its line in the list says the same.
    assert (await host.journal.standing([done.session_id]))[done.session_id]["said"] == "no medlar was there"
    # Neither what it thought, nor what it called a tool with.
    assert (await host.search_journals("plum"))["found"] == []
    # What is left out as the rows are read changes nothing of what was said.
    whole, light = await host.ledger.read(lambda conn: [
        texts_of(normalize(facts_of(conn, [done.id])[done.id], rows_of(conn, [done.id], without=without)[done.id]))
        for without in ((), search._ONLY_THERE)
    ])
    assert whole == light and len(whole) == 3
    # One that said nothing itself: the report is what it said.
    quiet = await _over(host, await _dispatch(host, "look once more"))
    (report,) = [entry for entry in (await host.journal.page(quiet.session_id, before=None, limit=80))["entries"] if entry["type"] == "report"]
    (found,) = (await host.search_journals("quince"))["found"]
    assert [(place["entry"], place["what"]) for place in found["places"]] == [(report["id"], "reply")]
    # So it is of one that said it was through as it reported; of one that said the same word for word, it is there once.
    through = await _over(host, await _dispatch(host, "and once more"))
    assert [found["session"] for found in (await host.search_journals("sorb"))["found"]] == [through.session_id]
    assert (await host.journal.standing([through.session_id]))[through.session_id]["said"] == "no sorb was there"
    twice = await _over(host, await _dispatch(host, "and a last time"))
    (found,) = (await host.search_journals("figs"))["found"]
    assert (found["session"], found["total"]) == (twice.session_id, 1)


async def test_words_are_found_as_a_person_looks_for_them(host):
    moving = await opened(host, "Moving")
    await talked(host, moving, "\u628a\u642c\u5bb6\u6e05\u5355\u7406\u6210\u4e00\u5f20\u8868", text("Wrote the **Caf\u00e9 list** to `config.json`"))
    await talked(host, moving, "\u5f15\u8d8a\u3057\u306e\u30ea\u30b9\u30c8", text("\uc774\uc0ac \ubaa9\ub85d\uc744 \uc815\ub9ac\ud588\uc5b4\uc694"))
    for words, found in (
        ("\u6e05\u5355", "\u6e05\u5355"), ("\u8868", "\u8868"), ("\u30ea\u30b9", "\u30ea\u30b9"), ("\ubaa9\ub85d", "\ubaa9\ub85d"),
        ("wrote \u30fb list", "Wrotelist"), ("CAFE", "Caf\u00e9"), ("conf", "conf"), ("config.js", "config.js"), ("list config", "listconfig"), ("wrote", "Wrote"),
    ):
        assert await where(host, words) == [("Moving", found)], words
    # Not in the midst of a word; not in two texts; not a thing that is no word.
    for words in ("nfig", "\u5355\u6e05", "wrote \u6e05\u5355", "?!", '"', "\u0000"):
        assert await where(host, words) == [], words


def test_two_words_are_marked_where_they_are_two_and_not_where_they_are_one():
    sought = Sought.of("config.js")
    assert sought is not None
    # The index does not take the first for them: that is not where it was found.
    pieces = sought.pieces("configjs " + "word " * 50 + "config.json")
    assert [piece["text"] for piece in pieces if piece["found"]] == ["config.js"] and "configjs" not in "".join(piece["text"] for piece in pieces)
    together = Sought.of("\u8868abc")
    assert together is not None and [piece["found"] for piece in together.pieces("\u8868 abc, \u8868abc")] == [True, False, True]


def test_of_a_long_text_the_part_is_shown_where_the_words_are():
    sought = Sought.of("kitchen")
    assert sought is not None
    pieces = sought.pieces("word " * 100 + "the kitchen first, the Kitchen last " + "word " * 100)
    assert [piece["text"] for piece in pieces if piece["found"]] == ["kitchen", "Kitchen"]
    said = "".join(piece["text"] for piece in pieces)
    assert said.startswith("\u2026word the kitchen") and said.endswith("\u2026") and len(said) <= search._SHOWN + 2


async def test_it_is_read_when_somebody_looks_and_only_what_is_new(host, monkeypatch):
    read: list[list[str]] = []
    threads: set[int] = set()
    real = search._read

    def noted(conn: Any, ids: list[str]) -> Any:
        read.append(sorted(ids))
        threads.add(threading.get_ident())
        return real(conn, ids)

    monkeypatch.setattr(search, "_read", noted)
    moving = await opened(host, "Moving")
    first = await talked(host, moving, "the kitchen first", text("Done with the kitchen."))
    second = await talked(host, moving, "then the cellar", text("The cellar is"))
    assert not host.paths.journal_search().exists() and read == []
    assert await where(host, "kitchen") == [("Moving", "kitchen")]
    assert read == [sorted([first, second])] and threading.get_ident() not in threads
    await where(host, "cellar")
    assert len(read) == 1
    # A reply that goes on is one text still, and is there once.
    await host.ledger.append_event(second, *text(" empty now."))
    (found,) = (await host.search_journals("cellar empty"))["found"]
    assert (found["total"], read[1:]) == (1, [[second]])
    assert (await host.search_journals("cellar"))["found"][0]["total"] == 2


@pytest.mark.parametrize("heard", [True, False])
async def test_what_the_user_took_back_is_not_found_any_more(host, monkeypatch, heard):
    moving = await opened(host, "Moving")
    cid = await talked(host, moving, "the kitchen first", ("told", {"text": "burn the letters", "human": True}))
    # (Not begun yet.)
    other, _made = await host.ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="the attic second", user_text="the attic second", source="console", route="task_agent", session_id=moving,
    )
    assert await where(host, "letters") == [("Moving", "letters")] and await where(host, "second") == [("Moving", "second")]
    if not heard:
        # Also while the file has not heard of it: it has the words still.
        async def as_the_file_is() -> bool:
            return False

        monkeypatch.setattr(host.journal_search, "_caught_up", as_the_file_is)

    async def as_if_it_had() -> bool:
        # It came to its end by what it knew as it began.
        return True

    async def found(words: str) -> int:
        return sum(each["total"] for each in (await host.search_journals(words))["found"])
    seq = next(event.seq for event in await host.ledger.events(cid) if event.type == "told")

    def taken_back(conn: Any) -> None:
        conn.execute("UPDATE events SET type = 'taken_back' WHERE commission_id = ? AND seq = ?", (cid, seq))
        host.ledger._event(conn, cid, "taken_back", {"of": seq})

    await host.ledger.run(taken_back)
    assert await found("letters") == 0 and await found("second") == 1
    # What else was said there is held back with it as long as that is so, and it is not said that this is all.
    monkeypatch.setattr(host.journal_search, "_caught_up", host.journal_search._caught_up if heard else as_if_it_had)
    kitchen = await host.search_journals("kitchen")
    assert (len(kitchen["found"]), kitchen["whole"]) == ((1, True) if heard else (0, False))
    second = await host.search_journals("second")
    assert (len(second["found"]), second["whole"]) == (1, True)
    # All of it, before it was begun.
    await host.ledger.append_event(other.id, "status", {"from": "queued", "to": "cancelled", "reason": "stopped"})
    assert await found("second") == 1
    await host.was_taken_back(other.id)
    assert await found("second") == 0


@pytest.mark.parametrize("harm", ["gone", "garbage", "a table is missing", "of an earlier build", "gone while it is open"])
async def test_a_file_that_cannot_be_used_is_made_anew(host, monkeypatch, harm):
    moving = await opened(host, "Moving")
    await talked(host, moving, "the kitchen first")
    assert await where(host, "kitchen") == [("Moving", "kitchen")]
    file, path = host.journal_search._file, host.paths.journal_search()
    if harm == "a table is missing":
        await host.journal_search._on(lambda _file: file.conn().execute("DROP TABLE words"))
        # Found out as it is looked in: told that there is more to come.
        answer = await host.search_journals("kitchen")
        assert (answer["found"], answer["whole"]) == ([], False)
    elif harm == "gone while it is open":
        # (Not everywhere can it be taken away then: as SQLite says it.) Written to, it says so; read, it does not.
        real, refused = search._File._written, []

        def written(self: Any, work: Any) -> Any:
            if refused:
                return real(self, work)
            refused.append(True)
            failure = sqlite3.OperationalError("attempt to write a readonly database")
            failure.sqlite_errorcode = sqlite3.SQLITE_READONLY_DBMOVED
            raise failure

        monkeypatch.setattr(search._File, "_written", written)
        await talked(host, moving, "the attic next")
        assert await where(host, "attic") == [("Moving", "attic")] and refused
    else:
        await host.journal_search._on(lambda _file: file.close())
        if harm == "gone":
            path.unlink()
        elif harm == "garbage":
            path.write_bytes(b"not a database at all" * 500)
        else:
            await host.journal_search._on(lambda _file: file.conn().execute("PRAGMA user_version=99"))
            await host.journal_search._on(lambda _file: file.close())
    assert await where(host, "kitchen") == [("Moving", "kitchen")]


async def test_an_earlier_copy_of_the_ledger_that_was_gone_on_with_is_known_for_another(host):
    moving = await opened(host, "Moving")
    await talked(host, moving, "count the apples")
    other = await talked(host, moving, "the rest", text("There are pears."))
    assert await where(host, "pears") == [("Moving", "pears")]

    def otherwise(conn: Any) -> None:
        # The same rows by number, and more of them by now: other things were written there since the copy was made.
        conn.execute("UPDATE events SET ts = ts + 1, payload = REPLACE(payload, 'pears', 'plums') WHERE commission_id = ?", (other,))

    await host.ledger.run(otherwise)
    await talked(host, moving, "and on")
    assert await where(host, "plums") == [("Moving", "plums")]
    assert (await host.search_journals("pears"))["found"] == []


def test_what_counts_as_a_character_that_is_a_word_is_what_the_index_takes_for_one():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE words USING fts5(text, tokenize='unicode61 remove_diacritics 2')")
    conn.execute("CREATE VIRTUAL TABLE seen USING fts5vocab(words, 'instance')")
    kana = range(0x3000, 0x3100)
    conn.executemany("INSERT INTO words (rowid, text) VALUES (?, ?)", ((code, chr(code)) for code in kana))
    taken = {row[0] for row in conn.execute("SELECT doc FROM seen")}
    conn.close()
    alone = {code for code in kana if search._CHARACTER.match(chr(code))}
    assert alone <= taken and 0x30FB not in alone and 0x30FC in alone


async def test_what_another_ledger_said_is_not_told_as_this_ones(host):
    moving = await opened(host, "Moving")
    cid = await talked(host, moving, "the kitchen first")
    assert await where(host, "kitchen") == [("Moving", "kitchen")]
    # Another one in its place, as after the storage location was changed: not what was read before.
    await host.ledger.run(lambda conn: conn.execute("UPDATE events SET ts = ts + 1 WHERE rowid = (SELECT MIN(rowid) FROM events)"))
    await host.ledger.run(lambda conn: conn.execute("UPDATE commissions SET user_text = 'the attic first' WHERE id = ?", (cid,)))
    assert await where(host, "kitchen") == []
    assert await where(host, "attic") == [("Moving", "attic")]


async def test_an_answer_does_not_wait_for_all_to_be_read_and_says_so(host, monkeypatch):
    moving = await opened(host, "Moving")
    old = await talked(host, moving, "the kitchen in spring")
    new = await talked(host, moving, "the kitchen in autumn")
    monkeypatch.setattr(search, "_COMMISSIONS_AT_A_TIME", 1)
    monkeypatch.setattr(search, "WAIT_SECONDS", 0.5)
    gate, real = threading.Event(), search._read

    def slow(conn: Any, ids: list[str]) -> Any:
        if ids == [old]:
            assert gate.wait(20)
        return real(conn, ids)

    monkeypatch.setattr(search, "_read", slow)
    answer = await host.search_journals("kitchen")
    # The latest is read first.
    assert (answer["whole"], [place["commission"] for place in answer["found"][0]["places"]]) == (False, [new])
    gate.set()
    await asyncio.wait({host.journal_search._filling})
    answer = await host.search_journals("kitchen")
    assert (answer["whole"], answer["found"][0]["total"]) == (True, 2)


async def test_much_that_was_said_is_put_in_a_little_at_a_time_and_others_get_in_between(host, monkeypatch):
    moving = await opened(host, "Moving")
    turns = [event for n in range(5) for event in (("turn_start", {}), text(f"box {n} is packed"), ("message_end", {}))]
    await talked(host, moving, "pack the boxes", *turns)
    monkeypatch.setattr(search, "_SLICE_SECONDS", -1.0)
    real, all_in = search._File.take, []

    def noted(file: Any, read: Any) -> bool:
        all_in.append(real(file, read))
        return all_in[-1]

    monkeypatch.setattr(search._File, "take", noted)
    (found,) = (await host.search_journals("box"))["found"]
    assert found["total"] == 6 and len(all_in) > 6 and all_in[-1] is True and not any(all_in[:-1])
    # What is not there any more goes out so as well, and so does all of a commission.
    index, (of,) = host.journal_search, {place["commission"] for place in found["places"]}

    async def left() -> int:
        return await index._on(lambda file: len(file.matching(Sought.of("box"))))

    assert await index._on(lambda file: real(file, [(of, 1, [])])) is False and await left() == 5
    await index._through(lambda file: file.take([(of, 1, [])]))
    assert await left() == 0


@pytest.mark.parametrize("names", [("Attic", "Barn"), ("Attic",)])
async def test_what_the_file_has_under_a_number_since_is_not_told_as_what_was_found(host, monkeypatch, names):
    # (Of another commission, or something else that was said in the same.)
    for session in [await opened(host, name) for name in names]:
        await talked(host, session, "sweep it", *([text("I sweep")] if len(names) == 1 else []))
    assert sum(each["total"] for each in (await host.search_journals("sweep"))["found"]) == 2
    real = search._File.places

    def another(file: Any, numbers: Any, sought: Any) -> Any:
        # Made anew since it was looked in: the numbers stand for each other's.
        found = real(file, numbers, sought)
        return dict(zip(found, reversed(list(found.values()))))

    monkeypatch.setattr(search._File, "places", another)
    assert (await host.search_journals("sweep"))["found"] == []


async def test_sessions_come_the_one_last_said_in_first_and_a_page_at_a_time(host, monkeypatch):
    monkeypatch.setattr(search, "PAGE_SESSIONS", 2)
    clock = host.ledger._clock
    names = ["Attic", "Barn", "Cellar"]
    ids = {name: await opened(host, name) for name in names}
    for at, name in enumerate(["Attic", "Barn", "Cellar", "Attic", "Attic", "Attic"]):
        monkeypatch.setattr(host.ledger, "_clock", lambda at=at: clock() + at * 60)
        await talked(host, ids[name], f"sweep it, {name}")
    answer = await host.search_journals("sweep")
    assert [(each["who"]["name"], each["total"], len(each["places"])) for each in answer["found"]] == [("Attic", 4, 3), ("Cellar", 1, 1)]
    assert answer["next"] == 2
    rest = await host.search_journals("sweep", offset=2)
    assert ([each["who"]["name"] for each in rest["found"]], rest["next"]) == (["Barn"], None)
    # Of one that is asked for alone, all of them, and those a page at a time as well.
    (alone,) = (await host.search_journals("sweep", session_id=ids["Attic"]))["found"]
    assert len(alone["places"]) == 4 and [place["at"] for place in alone["places"]] == sorted((place["at"] for place in alone["places"]), reverse=True)
    monkeypatch.setattr(search, "PLACES_OF_ONE", 3)
    told, offset = [], 0
    while offset is not None:
        part = await host.search_journals("sweep", session_id=ids["Attic"], offset=offset)
        assert part["found"][0]["total"] == 4
        told.append(part["found"][0]["places"])
        offset = part["next"]
    assert [len(some) for some in told] == [3, 1] and [*told[0], *told[1]] == alone["places"]
    past = await host.search_journals("sweep", session_id=ids["Attic"], offset=4)
    assert (past["found"], past["next"]) == ([], None)


async def test_one_another_started_and_a_copy_are_found_for_as_long_as_they_are_listed(host, monkeypatch):
    lead, session = await _lead(host, "house", "do up the house")
    await _working(host, lead.id)
    painter, _made = await _child(host, lead, "painter")
    await host.ledger.append_events(painter.id, [("turn_start", {}), text("The loft is painted.")])
    copy = await host.ledger.create_session(
        lanlan_name="Lan", name="house/copy", kind="fork", project="house", forked_from=session.id, forked_at="e1"
    )
    await talked(host, copy.id, "is the loft dry?")

    async def found() -> set[str]:
        answer = await host.search_journals("loft")
        assert all(each["who"]["id"] == each["session"] and not each["who"]["archived"] for each in answer["found"])
        listed = {row["id"] for row in (await listing.listing(host, archived=False))["sessions"]}
        assert {each["session"] for each in answer["found"]} <= listed
        return {each["session"] for each in answer["found"]}

    assert await found() == {painter.session_id, copy.id}
    # They are there for a while only: neither can be kept at the top, but the one they belong to.
    # A member the leader has made lasts, though it has that one to thank for it as well.
    member = await host.ledger.create_session(lanlan_name="Lan", name="house/member", kind="line", project="house", parent_id=session.id)
    each = [painter.session_id, copy.id, session.id, member.id]
    rows = {row["id"]: row["lasts"] for row in (await listing.listing(host, archived=False))["sessions"]}
    assert [rows[one] for one in each] == [await host.pin_session(one, True) is not None for one in each] == [False, False, True, True]
    # Its part is over, and some time went by: it is in no list any more, and is not led to.
    await _done(host, painter.id)
    moved = await host.ledger.transition(lead.id, "done", reason="test", result_summary="done")
    assert moved.applied, moved.refusal
    clock = host.ledger._clock
    monkeypatch.setattr(host.ledger, "_clock", lambda: clock() + 3600.0)
    await host.ledger.run(lambda conn: conn.execute("UPDATE commissions SET updated_at = updated_at - 3600"))
    assert painter.session_id not in await found()


async def test_one_that_was_put_away_is_found_and_one_no_page_shows_is_not(host):
    kept, past = await opened(host, "Kept"), await opened(host, "Past")
    for session in (kept, past):
        await talked(host, session, "sweep the yard")
        await host.ledger.run(lambda conn: conn.execute("UPDATE commissions SET status = 'done'"))
        await host.ledger.dismiss_agent(session)
    # It works in another session now: what it did before is in no list.
    await host.ledger.recall_agent(past, into={"kind": "single"})
    (found,) = (await host.search_journals("sweep"))["found"]
    assert (found["session"], found["who"]["archived"]) == (kept, True)


async def test_the_disk_being_full_is_told_as_such(host, monkeypatch):
    moving = await opened(host, "Moving")
    await talked(host, moving, "sweep the yard")

    def full(*_args: Any) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(search._File, "take", full)
    with pytest.raises(search.SearchUnavailable):
        await host.search_journals("sweep")
    monkeypatch.undo()
    assert await where(host, "sweep") == [("Moving", "sweep")]
