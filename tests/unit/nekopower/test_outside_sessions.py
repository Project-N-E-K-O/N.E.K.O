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

"""The sessions the user has in other programs, as the host lists, reads, follows, goes on with and deletes them.

Design document ``08``. The other program is a way of the test's own, over
the sessions of the fake agent (``fake_acp.py``), which the driver then takes up.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from nekopower.outside.types import Abilities, Item, Listed, Listing, OutsideRefused, Reading, Turn, Way
from tests.unit.nekopower.host_fakes import wait_status, wait_until
from tests.unit.nekopower.test_host_familiar_accounts import HEADERS, at  # noqa: F401

pytestmark = pytest.mark.integration_serial


class Theirs(Way):
    """The other program: what it has is what the test puts there."""

    kind = "fake"
    abilities = Abilities(timed=True, renames=True, archives=False, deletes="for_good")

    def __init__(self) -> None:
        super().__init__(None)
        self.rows: dict[str, Listed] = {}
        self.turns: dict[str, list[Turn]] = {}
        self.refuses: OutsideRefused | None = None
        self.renamed: list[tuple[str, str]] = []

    def put(self, foreign_id: str, *said: str, workdir: str = "", title: str = "", age: float = 0.0) -> None:
        now = time.time() - age
        self.rows[foreign_id] = Listed(foreign_id, title=title, workdir=workdir, updated_at=now, created_at=now)
        self.turns[foreign_id] = []
        for text in said:
            self.say(foreign_id, text)

    def say(self, foreign_id: str, text: str, at: float | None = None) -> None:
        turns = self.turns[foreign_id]
        at = time.time() if at is None else at
        turns.append(Turn(f"t{len(turns)}", (
            Item(key="u", type="user", text=text, at=at), Item(key="r", type="reply", text=f"re: {text}", at=at),
        ), at=at, ended_at=at))

    async def list(self, place: Any, *, since: Any, limit: int, folders: Any, archived: bool) -> Listing:
        if self.refuses is not None:
            raise self.refuses
        return Listing(tuple(row for row in self.rows.values() if since is None or (row.updated_at or 0) >= since))

    async def stamp(self, place: Any, listed: Listed) -> str | None:
        if listed.foreign_id not in self.rows:
            raise OutsideRefused("gone")
        return str(len(self.turns[listed.foreign_id]))

    async def read(self, place: Any, listed: Listed) -> Reading:
        return Reading(tuple(self.turns[listed.foreign_id]))

    async def rename(self, place: Any, listed: Listed, title: str) -> None:
        self.renamed.append((listed.foreign_id, title))

    async def delete(self, place: Any, listed: Listed) -> None:
        if self.refuses is not None:
            raise self.refuses
        self.rows.pop(listed.foreign_id, None)


@pytest.fixture
def there(at: Any, monkeypatch: Any) -> tuple[Any, Any, Any, Theirs]:  # noqa: F811
    host, client, driver = at
    theirs = Theirs()
    monkeypatch.setattr("nekopower.host.outside.WAYS", {"fake": ("", "")})
    monkeypatch.setattr(host.outside, "_ways_of", lambda _kind, _talks: theirs)
    monkeypatch.setattr(driver.finder, "look", lambda **_more: (driver.found("fake"), None))
    return host, client, driver, theirs


async def listed(host: Any, **chosen: Any) -> dict[str, Any]:
    """The list once every place was asked, after all that was done from here."""
    # What was renamed, put away or deleted from here in the very tick of the clock a place is asked in counts as done
    # since, and what the place tells of it is left out. A tick is 16 ms on Windows, and a test asks within 2.
    records = host.outside.records
    done = max((*records._touched.values(), *records._dropped.values()), default=-1.0)
    await wait_until(lambda: host.ledger._clock() > done, what="the clock going on")
    chosen.setdefault("days", 30)
    host.outside.refresh(days=chosen["days"])
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked")
    return await host.outside.listing(**chosen)


def said(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["text"] for entry in entries if entry["type"] in ("brief", "reply")]


def in_the_agent(driver: Any, foreign_id: str, cwd: Path) -> None:
    """Have the fake agent know a session, and no other, as one the user began in it."""
    known = driver.home / "fake-sessions"
    if known.exists():
        shutil.rmtree(known)
    known.mkdir(parents=True)
    (known / f"{foreign_id}.json").write_text(json.dumps({"cwd": str(cwd), "said": []}), encoding="utf-8")


async def test_they_are_listed_read_and_followed_and_are_nobodys_commission(there):
    host, client, _driver, theirs = there
    theirs.put("one", "hello", title="First")
    theirs.put("old", "long ago", age=90 * 86400)
    found = await listed(host)
    assert [(row["title"], row["runtime"], row["account"]) for row in found["sessions"]] == [("First", "fake", "own")]
    assert found["places"][0]["state"] == "done" and found["kinds"] == {"fake": 1}
    assert len((await listed(host, days=None))["sessions"]) == 2
    session = found["sessions"][0]["id"]
    # Read as somebody looks at it, by the same journal as any session.
    opened = await client.post(f"/console/outside/{session}/open", headers=HEADERS)
    assert opened.status_code == 200
    page = (await client.get(f"/console/sessions/{session}/journal", headers=HEADERS)).json()
    assert [entry["type"] for entry in page["entries"]] == ["turn", "brief", "reply"]
    assert said(page["entries"]) == ["hello", "re: hello"] and page["entries"][1]["from"] == "user"
    assert abs(page["entries"][0]["at"] - theirs.turns["one"][0].at) < 0.01 and page["entries"][0]["end"] == "done"
    theirs.say("one", "more")
    assert await host.outside.follow(session) is True and await host.outside.follow(session) is False
    more = await host.journal.changes(session, since=page["entries"][-1]["rev"], limit=80)
    assert said(more["entries"]) == ["more", "re: more"]
    # No task agent, no commission, nothing on the board or the timeline.
    assert await host.ledger.get_session(session) is None
    assert (await host.sessions_listing())["sessions"] == []
    assert (await host.ledger.timeline(project=None, lanlan_name=None, after=None, limit=50))["entries"] == []


async def test_what_was_changed_there_is_written_anew_and_no_row_number_is_given_twice(there):
    host, _client, _driver, theirs = there
    theirs.put("one", "a", "b")
    session = (await listed(host))["sessions"][0]["id"]
    before = await host.outside.open(session)
    top = await host.ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])
    theirs.turns["one"] = theirs.turns["one"][:1]
    theirs.say("one", "c")
    theirs.turns["one"][1] = Turn("other", theirs.turns["one"][1].items, at=1.0, ended_at=1.0)
    theirs.say("one", "d")
    after = await host.outside.open(session)
    assert after.epoch == before.epoch + 1
    entries = await host.journal.entries(session)
    assert said(entries) == ["a", "re: a", "c", "re: c", "d", "re: d"] and min(entry["cursor"] for entry in entries) > top
    await host.outside.records.drop(session)
    left = await host.ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])
    assert left > max(entry["rev"] for entry in entries) and await host.journal.entries(session) == []


async def test_going_on_takes_that_session_up_and_says_only_what_the_user_said(there, tmp_path):
    host, client, driver, theirs = there
    work = tmp_path / "work"
    work.mkdir()
    theirs.put("theirs-1", "begin", workdir=str(work), title="Fix the shop")
    in_the_agent(driver, "theirs-1", work)
    session = (await listed(host))["sessions"][0]["id"]
    answer = await client.post(f"/console/sessions/{session}/commissions", headers=HEADERS, json={"text": "!say fine"})
    assert answer.status_code == 200, answer.text
    # The fake agent writes nothing into the other program's record: what was said there now is ours.
    theirs.say("theirs-1", "!say fine")
    commission = await wait_status(host, answer.json()["commission_id"], "done", "failed", "blocked")
    assert commission.status == "done", commission.status_reason
    kept = await host.ledger.get_session(session)
    assert (kept.kind, kept.wanted_runtime or kept.runtime, kept.workdir) == ("outside", "fake", str(work))
    record = [json.loads(line) for line in (driver.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()]
    assert not [row for row in record if row["kind"] == "session/new"]
    taken = next(row for row in record if row["kind"] in ("session/resume", "session/load"))
    assert taken["session"] == "theirs-1" and taken["services"] == {}
    prompt = next(row for row in record if row["kind"] == "session/prompt")
    assert prompt["text"] == "!say fine"
    # Once it is over, what was done here is passed over there; what is said there after is read on.
    await wait_until(lambda: not host.outside._settling, what="passing over what was done here")
    theirs.say("theirs-1", "from the terminal", at=time.time() + 60)
    assert await host.outside.follow(session) is True
    told = said(await host.journal.entries(session))
    assert told == ["begin", "re: begin", "!say fine", "fine", "from the terminal", "re: from the terminal"]
    # It is a session of the host's own now, and no longer among the others.
    assert (await host.outside.listing(days=30))["sessions"] == []


async def test_one_that_cannot_be_taken_up_is_left_alone_and_no_other_is_begun(there, tmp_path):
    host, client, driver, theirs = there
    theirs.put("theirs-1", "begin", workdir=str(tmp_path / "gone"))
    session = (await listed(host))["sessions"][0]["id"]
    answer = await client.post(f"/console/sessions/{session}/commissions", headers=HEADERS, json={"text": "go on"})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "outside_folder_gone")
    assert await host.ledger.get_session(session) is None
    # Its folder is there, and the agent has no such session.
    (tmp_path / "gone").mkdir()
    in_the_agent(driver, "another", tmp_path)
    answer = await client.post(f"/console/sessions/{session}/commissions", headers=HEADERS, json={"text": "go on"})
    commission = await wait_status(host, answer.json()["commission_id"], "blocked", "failed", "done")
    assert commission.status == "blocked"
    # Nor may the built-in runtime take it over, which has none of what was said in it.
    assert await host.task_agents.stuck_on_runtime(commission) is None
    assert await host.task_agents.give_to_builtin(commission.id) is False
    record = [json.loads(line) for line in (driver.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()]
    assert not [row for row in record if row["kind"] in ("session/new", "session/prompt")]


async def test_deleting_is_done_there_first_and_a_refusal_leaves_it(there):
    host, client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    theirs.refuses = OutsideRefused("in_use", "open elsewhere")
    answer = await client.delete(f"/console/outside/{session}", headers=HEADERS)
    assert answer.json()["detail"] == {"code": "outside_in_use", "message": "open elsewhere"}
    assert (await host.outside.records.get(session)).deleting_at is None and "one" in theirs.rows
    theirs.refuses = None
    answer = await client.delete(f"/console/outside/{session}", headers=HEADERS)
    assert answer.status_code == 200
    assert "one" not in theirs.rows and await host.outside.records.get(session) is None


async def test_names_go_there_and_what_there_cannot_be_done_stays_here(there):
    host, client, _driver, theirs = there
    theirs.put("one", "a", title="old")
    session = (await listed(host))["sessions"][0]["id"]
    renamed = (await client.patch(f"/console/outside/{session}", headers=HEADERS, json={"title": " new  name "})).json()
    assert renamed["there"] is True and theirs.renamed == [("one", "new name")] and renamed["session"]["title"] == "new name"
    archived = (await client.patch(f"/console/outside/{session}", headers=HEADERS, json={"archived": True})).json()
    assert archived["there"] is False and (await host.outside.listing(days=30))["sessions"] == []
    assert [row["id"] for row in (await host.outside.listing(days=30, hidden=True))["sessions"]] == [session]


async def test_a_place_that_does_not_answer_leaves_what_was_known_and_one_gone_is_marked(there):
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    theirs.put("two", "b")
    assert len((await listed(host))["sessions"]) == 2
    theirs.refuses = OutsideRefused("not_signed_in")
    found = await listed(host)
    assert found["places"][0]["code"] == "not_signed_in" and not any(row["missing"] for row in found["sessions"])
    theirs.refuses = None
    del theirs.rows["two"]
    assert sorted(row["missing"] for row in (await listed(host))["sessions"]) == [False, True]


async def test_a_page_may_ask_for_as_many_as_it_does(there):
    from nekopower.host.outside_records import PAGE_MAX

    _host, client, _driver, _theirs = there
    store = Path(__file__).parents[3] / "frontend/plugin-manager/src/agency/outside/store.ts"
    (most,) = [int(line.split("=")[1]) for line in store.read_text(encoding="utf-8").splitlines() if line.startswith("const MOST = ")]
    assert most == PAGE_MAX
    answers = [await client.get(f"/console/outside?limit={limit}", headers=HEADERS) for limit in (most, most + 1)]
    assert [answer.status_code for answer in answers] == [200, 400]
