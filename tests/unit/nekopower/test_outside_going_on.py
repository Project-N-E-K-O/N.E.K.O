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

"""Going on with a session of another program (design document ``08``): it stays the user's own, whatever happens around it.

What may go wrong between the two programs: it cannot be taken up any more,
something is said there meanwhile, it is deleted, its accounts change. And
that the host keeps to itself what it says and does with its own sessions.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.agent_server.api_console import build_console_router
from config import nekopower_settings
from nekopower.acp.errors import AcpUnavailable
from nekopower.host.journal import search
from nekopower.host.journal.reader import _later
from nekopower.host.journal.stream import Note
from nekopower.host.outside import _Ours
from nekopower.host.outside_records import OurTurns
from nekopower.host.task_agents.types import _Session
from nekopower.outside import sharing
from nekopower.outside.types import Abilities, Item, Listing, OutsideRefused, Turn
from nekopower.runtime_drivers import AccountRefused
from tests.unit.nekopower import test_acp_driver as drivers
from tests.unit.nekopower.host_fakes import let_go, wait_status, wait_until
from tests.unit.nekopower.test_acp_driver import agent  # noqa: F401
from tests.unit.nekopower.test_host_familiar_accounts import HEADERS, at  # noqa: F401
from tests.unit.nekopower.test_outside_sessions import in_the_agent, listed, said, there  # noqa: F401

pytestmark = pytest.mark.integration_serial


async def begun(there: Any, tmp_path: Path) -> tuple[Any, Any, Any, Any, str]:  # noqa: F811
    """A session the user has there, which the agent has as well."""
    host, client, driver, theirs = there
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    theirs.put("theirs-1", "begin", workdir=str(work), title="Fix the shop")
    in_the_agent(driver, "theirs-1", work)
    return host, client, driver, theirs, (await listed(host))["sessions"][0]["id"]


async def say(client: Any, session: str, text: str) -> Any:
    return await client.post(f"/console/sessions/{session}/commissions", headers=HEADERS, json={"text": text})


async def over(host: Any, answer: Any) -> Any:
    assert answer.status_code == 200, answer.text
    return await wait_status(host, answer.json()["commission_id"], "done", "failed", "blocked")


async def gone_on(there: Any, tmp_path: Path) -> tuple[Any, Any, Any, Any, str]:  # noqa: F811
    """One in which the user said something here already."""
    host, client, driver, theirs, session = await begun(there, tmp_path)
    answer = await say(client, session, "!say fine")
    theirs.say("theirs-1", "!say fine")
    assert (await over(host, answer)).status == "done"
    await settled(host)
    await let_go(host)
    return host, client, driver, theirs, session


async def settled(host: Any) -> None:
    await wait_until(lambda: not host.outside._settling, timeout=12, what="passing over what was done here")


def prompts(driver: Any) -> list[str]:
    return [row["text"] for row in driver.record("session/prompt")]


# -- it is taken up, or nothing is ------------------------------------------------------


async def test_no_other_runtime_takes_its_place_however_much_was_said_here(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, driver, _theirs, session = await gone_on(there, tmp_path)
    # Its program has it no more, though its list still tells of it.
    shutil.rmtree(driver.home / "fake-sessions")
    commission = await over(host, await say(client, session, "go on"))
    assert commission.status == "blocked"
    # Nor where the program itself cannot be used.
    await host.ledger.transition(commission.id, "cancelled", reason="put away")

    async def prepare(_runtime: Any, _model: Any) -> None:
        raise AcpUnavailable("it is too old", code="runtime_too_old")

    monkeypatch.setattr(driver, "prepare", prepare)
    commission = await over(host, await say(client, session, "go on"))
    assert commission.status == "blocked"
    kept = await host.ledger.get_session(session)
    assert (kept.runtime, len(prompts(driver))) == ("fake", 1)
    assert await host.task_agents.give_to_builtin(commission.id) is False


async def test_nothing_but_the_users_words_is_said_in_it_at_a_limit(tmp_path, agent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)

    async def budget(_session: str, _payload: Any) -> dict[str, Any]:
        return {"allow": True}

    driver = agent(drivers.HostCallbacks(budget=budget))
    spec = drivers.make_spec(tmp_path, resume_only="theirs-1")
    in_the_agent(driver, "theirs-1", Path(spec.workdir))
    await driver.started(spec)
    ended = await driver.run("s1", "!sleep 30", timeout=30, opening=True)
    assert (prompts(driver), ended["reason"]) == (["!sleep 30"], "completed")


async def test_what_the_user_says_as_they_refuse_something_is_not_lost(tmp_path, agent):  # noqa: F811
    async def refuse(_session: str, _payload: Any) -> dict[str, Any]:
        await driver.runtime.steer("s1", "not that, do this")
        return {"allow": False}

    driver = agent(drivers.HostCallbacks(decide_permission=refuse), FAKE_ACP_REFUSED_ENDS="1")
    spec = drivers.make_spec(tmp_path, resume_only="theirs-1")
    in_the_agent(driver, "theirs-1", Path(spec.workdir))
    await driver.started(spec)
    await driver.run("s1", drivers._call(kind="execute", rawInput={"command": "node --version"}))
    assert prompts(driver)[1:] == ["not that, do this"]


# -- it is the user's, and no task agent's ------------------------------------------------


async def test_no_work_is_given_to_it_and_no_task_agent_knows_of_it(there, tmp_path):  # noqa: F811
    host, _client, driver, _theirs, session = await gone_on(there, tmp_path)
    asked, _filed = await host.ledger.create(
        title="x", dispatch_text="fix the shop", lanlan_name="Lan", user_text="fix the shop", source="dispatch", route="task_agent",
    )
    # What she hands out is held against the task agents she has: it is none of them.
    assert (await host.task_agents.families.standing(asked)).agent(session) is None
    # It joins no project either.
    assert await host.ledger.adopt([session], "shop") == []
    # Another session neither finds it, nor reads it, nor writes to it.
    caller = await host.ledger.create_session(name="Scout", lanlan_name="Lan", kind="single")
    at_work, _filed = await host.ledger.create(
        title="y", dispatch_text="y", lanlan_name="Lan", user_text="y", source="dispatch", route="task_agent", session_id=caller.id,
    )
    await host.ledger.transition(at_work.id, "working", reason="started")
    host.task_agents._sessions[at_work.id] = _Session(commission_id=at_work.id, session_id=caller.id)
    host.task_agents._held_by[caller.id] = at_work.id
    try:
        told = await host.task_agents._cb_session_list(caller.id, {})
        assert "Scout" in told["text"] and "Fix the shop" not in told["text"]
        for call, payload in (
            (host.task_agents._cb_session_read, {"session": session}),
            (host.task_agents._cb_session_send, {"to": session, "message": "words of another agent"}),
            (host.task_agents._cb_session_send, {"to": "Fix the shop", "message": "words of another agent"}),
        ):
            with pytest.raises(RuntimeError, match="No session is called"):
                await call(caller.id, payload)
    finally:
        host.task_agents._sessions.pop(at_work.id, None)
        host.task_agents._held_by.pop(caller.id, None)
    assert prompts(driver) == ["!say fine"]


async def test_no_model_is_asked_about_what_was_done_in_it(there, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_REVIEW_MIN_TOOL_CALLS", 0)
    host, _client, _driver, _theirs, session = await gone_on(there, tmp_path)
    (commission,) = await host.ledger.select(session_id=session)
    keeper = host.space_keeper

    class Asked:
        async def complete(self, *_args: Any, **_more: Any) -> str:
            raise AssertionError("a model was asked")

    monkeypatch.setattr(keeper, "_llm", Asked())
    assert await keeper.review(commission.id) in ("skipped", "already")
    outcome = [event.payload for event in await host.ledger.events(commission.id) if event.type == "review"]
    assert outcome == [{"status": "skipped", "reason": "outside"}]


# -- what is said there meanwhile ------------------------------------------------------


async def test_what_could_not_be_read_before_is_not_taken_for_ours(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, _driver, theirs, session = await begun(there, tmp_path)
    await host.outside.open(session)
    theirs.say("theirs-1", "said in the terminal meanwhile")
    real = theirs.read

    async def silent(_place: Any, _listed: Any) -> Any:
        raise OutsideRefused("timeout")

    monkeypatch.setattr(theirs, "read", silent)
    answer = await say(client, session, "!say fine")
    monkeypatch.setattr(theirs, "read", real)
    theirs.say("theirs-1", "!say fine")
    await over(host, answer)
    await settled(host)
    await host.outside.follow(session)
    told = said(await host.journal.entries(session))
    assert "said in the terminal meanwhile" in told and told.count("!say fine") == 1


async def test_ours_that_comes_on_record_there_late_is_not_told_twice(there, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("nekopower.host.outside._SETTLE_SECONDS", (0.05,))
    host, client, _driver, theirs, session = await begun(there, tmp_path)
    answer = await say(client, session, "!say fine")
    when = time.time()
    await over(host, answer)
    await settled(host)
    theirs.say("theirs-1", "!say fine", at=when)
    await host.outside.follow(session)
    assert said(await host.journal.entries(session)).count("!say fine") == 1


async def test_what_is_said_there_after_one_got_stuck_is_read(there, tmp_path):  # noqa: F811
    host, client, driver, theirs, session = await begun(there, tmp_path)
    await host.outside.open(session)
    in_the_agent(driver, "another", tmp_path)
    commission = await over(host, await say(client, session, "go on"))
    assert commission.status == "blocked"
    await settled(host)
    theirs.say("theirs-1", "hours later in the terminal", at=time.time() + 7200)
    assert (await host.ledger.transition(commission.id, "cancelled", reason="put away")).applied
    await settled(host)
    await host.outside.follow(session)
    assert "hours later in the terminal" in said(await host.journal.entries(session))


def turn(key: str, text: str, at: float | None = None) -> Turn:  # noqa: F811
    return Turn(key, (Item(key="u", type="user", text=text),), at=at)


@pytest.mark.parametrize(
    ("runs", "told", "words", "behind", "turns", "expected"),
    [
        # Told when each began: by that, and by nothing said before or after.
        ([(100.0, 110.0)], 0, ("go",), False, [turn("a", "early", 50), turn("b", "go", 101), turn("c", "late", 200)], {"b"}),
        # Two began while ours was at work: the one that says what the user said here.
        ([(100.0, 110.0)], 0, ("go",), False, [turn("a", "typed there", 100), turn("b", "go", 101)], {"b"}),
        # What the user added while it was at work is a turn of its own there.
        ([(100.0, 110.0)], 1, ("go", "and that"), False, [turn("a", "go", 101), turn("b", "and that", 105)], {"a", "b"}),
        # Not told when: the first of what is new, since all before was read.
        ([(100.0, 110.0)], 0, ("go",), False, [turn("a", "go, reworded"), turn("b", "late")], {"a"}),
        # Something before may not have been read: by what was said, or else the last.
        ([(100.0, 110.0)], 0, ("go",), True, [turn("a", "early"), turn("b", "go"), turn("c", "late")], {"b"}),
        ([(100.0, 110.0)], 0, ("go",), True, [turn("a", "early"), turn("b", "reworded")], {"b"}),
        # Nothing of ours is to come.
        ([], 0, (), False, [turn("a", "theirs")], set()),
    ],
)
def test_which_turns_are_ours(runs, told, words, behind, turns, expected):
    ours = _Ours(OurTurns(runs=runs, told=told, said=words), behind=behind)
    assert ours.among(turns) == expected
    assert not ours.missing()


def test_one_that_is_not_there_yet_is_missed():
    ours = _Ours(OurTurns(runs=[(100.0, 110.0)], said=("go",)), behind=False)
    assert ours.among([turn("a", "early", 50)]) == set() and ours.missing()


# -- deleting, and everything at once -----------------------------------------------------


async def test_one_that_is_deleted_while_it_is_listed_or_read_does_not_come_back(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "secret words")
    theirs.put("two", "other words")
    ids = {row["title"] or row["id"]: row["id"] for row in (await listed(host))["sessions"]}
    first, second = ids.values()
    held = {session: (await host.outside.records.get(session)).foreign_id for session in (first, second)}
    gate, asked = asyncio.Event(), asyncio.Event()
    real_list, real_read = theirs.list, theirs.read

    async def slow_list(place: Any, **more: Any) -> Any:
        told = await real_list(place, **more)
        asked.set()
        await gate.wait()
        return told

    async def slow_read(place: Any, row: Any) -> Any:
        told = await real_read(place, row)
        asked.set()
        await gate.wait()
        return told

    monkeypatch.setattr(theirs, "list", slow_list)
    host.outside.refresh(days=30)
    await asked.wait()
    await host.outside.delete(first)
    gate.set()
    await wait_until(lambda: host.outside._refreshing.done())
    monkeypatch.setattr(theirs, "list", real_list)
    assert held[first] not in theirs.rows
    assert [row["id"] for row in (await listed(host))["sessions"]] == [second]

    gate.clear()
    asked.clear()
    monkeypatch.setattr(theirs, "read", slow_read)
    reading = asyncio.ensure_future(host.outside.follow(second))
    await asked.wait()
    await host.outside.delete(second)
    gate.set()
    await reading
    left = await host.ledger.run(lambda conn: conn.execute(
        "SELECT COUNT(*) FROM events WHERE commission_id GLOB 'outside:?*'"
    ).fetchone()[0])
    assert left == 0


async def test_one_the_host_went_away_from_as_it_was_deleted_is_shown_again_where_it_is_there(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.records.note(session, deleting_at=time.time() - 3600)
    assert [row["id"] for row in (await listed(host))["sessions"]] == [session]


async def test_nothing_is_said_in_one_that_is_being_deleted(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, driver, theirs, session = await begun(there, tmp_path)
    gate, asked = asyncio.Event(), asyncio.Event()
    real = theirs.delete

    async def slow(place: Any, row: Any) -> None:
        asked.set()
        await gate.wait()
        await real(place, row)

    monkeypatch.setattr(theirs, "delete", slow)
    deleting = asyncio.ensure_future(host.outside.delete(session))
    await asked.wait()
    answer = await say(client, session, "!say fine")
    gate.set()
    await deleting
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "outside_gone")
    assert (await say(client, session, "!say more")).status_code == 404
    assert not driver.record("session/prompt") and not driver.record("session/new")


async def test_one_gone_on_with_is_listed_again_once_put_away_and_can_be_deleted(there, tmp_path):  # noqa: F811
    host, client, driver, theirs, session = await gone_on(there, tmp_path)
    assert (await listed(host))["sessions"] == []
    await host.dismiss(session)
    assert [row["id"] for row in (await listed(host))["sessions"]] == [session]
    # What the user says in it brings it back, the same one.
    answer = await say(client, session, "!say back")
    theirs.say("theirs-1", "!say back")
    assert (await over(host, answer)).status == "done"
    await settled(host)
    await let_go(host)
    assert (await listed(host))["sessions"] == [] and prompts(driver)[-1] == "!say back"
    # Deleted there, it is gone on with no more, and is not taken for one of the host's own.
    await host.outside.delete(session)
    assert "theirs-1" not in theirs.rows and (await listed(host))["sessions"] == []
    answer = await say(client, session, "!say more")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "outside_gone")
    assert "begin" not in said(await host.journal.entries(session))


# -- several accounts -----------------------------------------------------------------


async def test_one_that_an_account_has_no_more_is_gone_on_with_as_another_that_has_it(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    records, row = host.outside.records, theirs.rows["one"]

    async def told(account: str, *rows: Any) -> None:
        await records.put("fake", account, rows, whole=True, since=None, archived=True, projects={})

    await told("acct-x", row)
    await told("own", row)
    await told("acct-x")
    (held,) = (await records.listing())["sessions"]
    assert (held.account, held.accounts) == ("own", ("own",))


async def test_sharing_passes_over_an_account_that_cannot_be_used_and_takes_in_one_that_comes_later(there, tmp_path):  # noqa: F811
    host, client, driver, theirs = there
    theirs.abilities = Abilities(timed=True, deletes="for_good", shares="links")
    theirs.home_variable, theirs.home_folder, theirs.shared_folders = "FAKE_ACP_ACCOUNT", str(tmp_path / "own-home"), ("projects",)

    async def account(**given: Any) -> Any:
        return await client.post("/console/runtimes/fake/accounts", headers=HEADERS, json=given)

    one = (await account(login="key", key="k1", name="one")).json()["account"]["id"]
    await account(login="subscription", name="two", understood=True)
    shared = await client.post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": True})
    assert (shared.status_code, shared.json()["skipped"]) == (200, ["two"])
    three = (await account(login="key", key="k3", name="three")).json()["account"]["id"]
    await listed(host)
    homes = [Path((await driver.accounts.environment("fake", name))["FAKE_ACP_ACCOUNT"]) for name in (one, three)]
    assert all(sharing.shares(tmp_path / "own-home", home, ("projects",)) for home in homes)
    # Parted again, an account keeps those that are gone on with as it, and nothing else.
    (tmp_path / "own-home" / "projects" / "shop").mkdir(parents=True)
    for name in ("theirs-1", "theirs-2"):
        (tmp_path / "own-home" / "projects" / "shop" / f"{name}.jsonl").write_text(name, encoding="utf-8")
    theirs.put("theirs-1", "a")
    await host.outside.records.put(
        "fake", one, [theirs.rows["theirs-1"]], whole=False, since=None, archived=True, projects={},
    )
    parted = await client.post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": False})
    assert parted.status_code == 200
    assert [path.name for path in homes[0].rglob("*.jsonl")] == ["theirs-1.jsonl"]
    assert list(homes[1].rglob("*.jsonl")) == []
    assert len(list((tmp_path / "own-home").rglob("*.jsonl"))) == 2


async def test_where_one_account_cannot_be_linked_none_is(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, driver, theirs = there
    theirs.abilities = Abilities(timed=True, deletes="for_good", shares="links")
    theirs.home_variable, theirs.home_folder, theirs.shared_folders = "FAKE_ACP_ACCOUNT", str(tmp_path / "own-home"), ("projects",)
    homes = []
    for name in ("one", "two"):
        made = await client.post("/console/runtimes/fake/accounts", headers=HEADERS, json={"login": "key", "key": name, "name": name})
        homes.append(Path((await driver.accounts.environment("fake", made.json()["account"]["id"]))["FAKE_ACP_ACCOUNT"]))
    real = sharing.share

    def second_fails(own: Path, home: Path, folders: Any) -> Any:
        if home == homes[1]:
            raise OSError(5, "in use")
        return real(own, home, folders)

    monkeypatch.setattr(sharing, "share", second_fails)
    answer = await client.post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": True})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "outside_in_use")
    assert not any(sharing.is_link(home / "projects") for home in homes)
    assert [each["shared"] for each in (await listed(host))["abilities"]] == [False]


# -- as a page has it --------------------------------------------------------------------------


async def test_one_gone_on_with_is_read_on_for_as_long_as_a_page_follows_it(there, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nekopower_settings, "OUTSIDE_FOLLOW_SECONDS", 0.05)
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    (row,) = (await client.get("/console/sessions", headers=HEADERS)).json()["sessions"]
    assert (row["id"], row["outside"]) == (session, True)
    # As after the host was started anew: nothing reads on, until a page connects.
    assert host.outside._watching is None or host.outside._watching.done()

    async def the_host() -> Any:
        return host

    router = build_console_router(the_host, lambda: "t")
    (route,) = [each for each in router.routes if getattr(each, "path", "").endswith("/stream")]

    class Page:
        headers: dict[str, str] = {}

        async def is_disconnected(self) -> bool:
            return False

    stream = (await route.endpoint(Page(), session=[session], after=None)).body_iterator
    await stream.__anext__()
    try:
        theirs.say("theirs-1", "from the terminal", at=time.time() + 60)

        async def told() -> bool:
            return "from the terminal" in said(await host.journal.entries(session))

        until = time.monotonic() + 10
        while not await told():
            assert time.monotonic() < until, "it was not read on"
            await asyncio.sleep(0.05)
    finally:
        await stream.aclose()


async def test_kinds_are_left_out_before_the_list_is_cut_and_counted_all_the_same(there):  # noqa: F811
    host, client, _driver, theirs = there
    theirs.put("one", "a")
    records, row = host.outside.records, theirs.rows["one"]
    await records.put("codex", "own", [row], whole=True, since=None, archived=True, projects={})
    await records.put("opencode", "own", [row], whole=True, since=None, archived=True, projects={})
    found = await records.listing(without=("codex",), limit=1)
    assert ([held.runtime for held in found["sessions"]], found["total"]) == (["opencode"], 1)
    assert found["kinds"] == {"codex": 1, "opencode": 1}
    answer = await client.get("/console/outside", headers=HEADERS, params=[("without", "codex"), ("without", "opencode")])
    assert "codex" in answer.json()["kinds"] and not {"codex", "opencode"} & {each["runtime"] for each in answer.json()["sessions"]}


async def test_one_that_goes_on_and_on_keeps_its_latest_rows_from_the_beginning_of_a_turn(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "turn 0")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.follow(session)
    monkeypatch.setattr(nekopower_settings, "OUTSIDE_ROWS_MAX", 20)
    for number in range(1, 12):
        theirs.say("one", f"turn {number}")
        await host.outside.follow(session)

    def rows(conn: Any) -> list[Any]:
        return [(row["type"], row["payload"]) for row in conn.execute(
            "SELECT type, payload FROM events WHERE commission_id = ? ORDER BY rowid", (f"outside:{session}",)
        )]

    kept = await host.ledger.run(rows)
    assert len(kept) <= 23 and kept[0][0] == "notice" and "outside_cut" in kept[0][1] and kept[1][0] == "turn_start"
    told = said(await host.journal.entries(session))
    assert told[-1] == "re: turn 11" and "turn 0" not in told
    # Read again there is nothing new, and it is not taken for written anew.
    assert await host.outside.follow(session) is False
    assert (await host.outside.records.get(session)).epoch == 0


async def test_a_page_is_told_of_one_in_which_nothing_is_left(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.open(session)
    hub = await host.journal_hub()
    listener = await hub.connect([session], None)
    try:
        # Its program took all of it back.
        theirs.turns["one"] = []
        await host.outside.follow(session)
        until = time.monotonic() + 10
        while True:
            note = await listener.next(1.0)
            assert time.monotonic() < until, "nothing was told of it"
            if note is not None and note.event == "outside" and note.data.get("session") == session:
                break
        assert note.data["epoch"] == (await host.outside.records.get(session)).epoch == 1
    finally:
        hub.disconnect(listener)
    assert said(await host.journal.entries(session)) == []


async def test_what_was_said_in_one_is_not_told_to_a_page_on_another_computer(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.put("theirs-2", "another", workdir=str(tmp_path))
    other = (await listed(host))["sessions"][0]["id"]
    await host.outside.open(other)
    mine = await host.ledger.create_session(name="Scout", lanlan_name="Lan", kind="single")
    paths = ("journal", "journal/outline", "journal?since=0", "journal/content?commission=x&seq=1&field=text")
    for path in paths[:3]:
        assert (await client.get(f"/console/sessions/{other}/{path}", headers=HEADERS)).status_code == 200
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: True)
    for one in (session, other):
        for path in paths:
            answer = await client.get(f"/console/sessions/{one}/{path}", headers=HEADERS)
            assert (answer.status_code, answer.json()["detail"]["code"]) == (501, "remote_backend")
    assert (await client.get(f"/console/sessions/{mine.id}/journal", headers=HEADERS)).status_code == 200


async def test_what_was_said_in_one_is_found_until_it_is_removed(there, tmp_path, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.put("theirs-2", "plum jam", workdir=str(tmp_path), title="Jam")
    theirs.put("theirs-3", "quince jelly", workdir=str(tmp_path), title="Jelly")
    ids = {row["title"]: row["id"] for row in (await listed(host))["sessions"]}
    other = ids["Jam"]
    # Only what was read of it is there to be looked through.
    assert (await host.search_journals("plum"))["found"] == []
    await host.outside.open(other)

    async def found(words: str, **more: Any) -> list[tuple[str, bool, bool]]:
        return [(each["session"], each["who"] is not None, each["theirs"] is not None) for each in (await host.search_journals(words, **more))["found"]]

    # One that was gone on with here is among the host's own as well.
    assert (await found("plum"), await found("begin"), await found("fine")) == ([(other, False, True)], [(session, True, False)], [(session, True, False)])
    for words in ("plum", "begin", "fine"):
        assert await found(words, outside=False) == []
    await host.outside.records.note(other, hidden=1)
    assert await found("plum") == []
    await host.outside.records.note(other, hidden=0)

    def held() -> int:
        return host.journal_search._file.conn().execute("SELECT COUNT(*) FROM said WHERE commission = ?", (f"outside:{other}",)).fetchone()[0]

    assert await host.journal_search._on(lambda _file: held()) > 0
    # Deleted, nothing of it is kept here either; at once, not when somebody looks next.
    await host.outside.delete(other)
    assert await host.journal_search._on(lambda _file: held()) == 0
    assert await found("plum") == []

    # Whatever is removed from the ledger is told no more, also where the file has it still: it hears of that later, or not at all.
    jelly = ids["Jelly"]
    await host.outside.open(jelly)
    assert await found("quince") == [(jelly, False, True)]
    records, index = host.outside.records, host.journal_search
    # Let go of, and opened anew and looked through before that is told here: it is told of what is gone, and what was read since stays.
    await records.clear(jelly)
    await host.outside.open(jelly)
    assert await found("quince") == [(jelly, False, True)]
    await index.forget_theirs(jelly)
    assert await found("quince") == [(jelly, False, True)]

    async def as_the_file_is() -> bool:
        return False

    monkeypatch.setattr(index, "_caught_up", as_the_file_is)

    async def texts(which: str) -> int:
        return await index._on(lambda file: file.conn().execute("SELECT COUNT(*) FROM said WHERE commission = ?", (f"outside:{which}",)).fetchone()[0])

    # Nobody looked at it for long: it is let go of, and stays in the list.
    assert await texts(jelly) > 0
    await records.clear(jelly)
    assert await texts(jelly) > 0 and await found("quince") == []
    # One that was gone on with: what was said here stays, and what was read of it does not.
    assert await found("begin") == [(session, True, False)] and await texts(session) > 0
    await records.drop(session)
    assert await texts(session) > 0 and await found("begin") == []


async def test_one_that_is_wanted_at_the_top_stays_there_however_long_it_was_out_of_use(there, tmp_path):  # noqa: F811
    host, _client, _driver, _theirs, session = await gone_on(there, tmp_path)
    past = host.ledger._clock() - 30 * 86400

    async def shown() -> list[tuple[bool, bool]]:
        await host.ledger.run(lambda conn: conn.execute("UPDATE sessions SET last_active_at = ?", (past,)))
        rows = (await host.sessions_listing())["sessions"]
        return [(row["archived"], row["pinned_at"] is not None) for row in rows if row["id"] == session]

    assert await shown() == []
    assert await host.pin_session(session, True)
    assert await shown() == [(False, True)]


async def test_a_journal_says_how_often_it_was_written_anew(there):  # noqa: F811
    host, client, _driver, theirs = there
    theirs.put("one", "a", "b")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.open(session)

    async def epochs() -> list[int]:
        return [(await client.get(f"/console/sessions/{session}/{path}", headers=HEADERS)).json()["epoch"]
                for path in ("journal", "journal/outline", "journal?since=0")]

    assert await epochs() == [0, 0, 0]
    # The user went back in it there, and said something else.
    theirs.turns["one"] = []
    theirs.say("one", "c")
    theirs.turns["one"] = [replace(each, key="other") for each in theirs.turns["one"]]
    await host.outside.follow(session)
    assert await epochs() == [1, 1, 1] and said(await host.journal.entries(session)) == ["c", "re: c"]


def test_where_ours_should_be_there_for_long_only_what_says_so_is_ours():
    late = _Ours(OurTurns(runs=[(100.0, 110.0)], said=("go",)), behind=False, late=True)
    # Ours never came to be on record there: what the user said since is not taken for it.
    assert late.among([turn("a", "typed there")]) == set()
    late = _Ours(OurTurns(runs=[(100.0, 110.0)], said=("go",)), behind=False, late=True)
    assert late.among([turn("a", "go"), turn("b", "typed there")]) == {"a"} and not late.missing()


async def test_what_is_written_as_it_is_read_is_not_missed(there):  # noqa: F811
    """Its program tells the same of it before and after: within a second, say, or as it is asked right after it was read."""
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    real = theirs.read

    async def goes_on(place: Any, row: Any) -> Any:
        told = await real(place, row)
        if len(theirs.turns["one"]) == 1:
            theirs.say("one", "just after")
        return told

    async def same(_place: Any, _row: Any) -> str:
        return "the same"

    theirs.read, theirs.stamp = goes_on, same
    await host.outside.follow(session)
    await host.outside.follow(session)
    assert "just after" in said(await host.journal.entries(session))
    # Nothing new: from here on it is not read again.
    await host.outside.follow(session)
    theirs.read = None
    assert await host.outside.follow(session) is False


async def test_one_that_is_gone_there_can_be_renamed_and_put_away_here(there):  # noqa: F811
    host, client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    theirs.rows.clear()
    assert (await listed(host))["sessions"][0]["missing"] is True
    answer = await client.patch(f"/console/outside/{session}", headers=HEADERS, json={"title": "kept"})
    assert (answer.status_code, answer.json()["there"], answer.json()["session"]["title"]) == (200, False, "kept")
    assert theirs.renamed == []


async def test_an_archived_one_that_its_program_does_not_tell_of_is_not_taken_for_gone(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    theirs.put("two", "b")
    records = host.outside.records
    rows = [replace(theirs.rows["one"], archived=True), theirs.rows["two"]]
    await records.put("fake", "own", rows, whole=True, since=None, archived=False, projects={})
    await records.put("fake", "own", [], whole=True, since=None, archived=False, projects={})
    told = (await records.listing(archived=True))["sessions"]
    assert {held.foreign_id: held.missing_since is None for held in told} == {"one": True, "two": False}


async def test_what_only_an_account_that_was_removed_had_is_gone_and_can_be_deleted(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    theirs.put("two", "b")
    records = host.outside.records
    await records.put("fake", "removed", list(theirs.rows.values()), whole=True, since=None, archived=True, projects={})
    await records.put("fake", "own", [theirs.rows["two"]], whole=True, since=None, archived=True, projects={})
    del theirs.rows["one"]
    told = {row["title"] or row["id"]: row for row in (await listed(host))["sessions"]}
    gone = [row for row in told.values() if row["missing"]]
    assert len(told) == 2 and len(gone) == 1
    await host.outside.delete(gone[0]["id"])
    # Deleted there, one that was the removed one's as well is gone as soon as nobody else has it.
    theirs.rows.clear()
    assert [row["missing"] for row in (await listed(host))["sessions"]] == [True]


async def _two_accounts(there: Any, tmp_path: Path) -> tuple[Any, Any, list[Path]]:  # noqa: F811
    host, client, driver, theirs = there
    theirs.abilities = Abilities(timed=True, deletes="for_good", shares="links")
    theirs.home_variable, theirs.home_folder, theirs.shared_folders = "FAKE_ACP_ACCOUNT", str(tmp_path / "own-home"), ("projects",)
    homes = []
    for name in ("one", "two"):
        made = await client.post("/console/runtimes/fake/accounts", headers=HEADERS, json={"login": "key", "key": name, "name": name})
        homes.append(Path((await driver.accounts.environment("fake", made.json()["account"]["id"]))["FAKE_ACP_ACCOUNT"]))
    return host, driver, homes


async def test_nothing_begins_as_an_account_while_its_folders_change_hands(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, homes = await _two_accounts(there, tmp_path)
    (first, *_rest) = [account.id for account in await driver.accounts.accounts("fake") if account.id != "own"]
    under_way, go_on = threading.Event(), threading.Event()
    real = sharing.share

    def slow(own: Path, home: Path, folders: Any) -> Any:
        under_way.set()
        assert go_on.wait(20)
        return real(own, home, folders)

    monkeypatch.setattr(sharing, "share", slow)
    sharing_now = asyncio.ensure_future(host.outside.share("fake", True))
    await asyncio.to_thread(under_way.wait, 20)
    begins = asyncio.ensure_future(driver.accounts.environment("fake", first))
    await asyncio.sleep(0.2)
    assert not begins.done()
    go_on.set()
    await sharing_now
    await asyncio.wait_for(begins, 10)
    assert all(sharing.is_link(home / "projects") for home in homes)


async def test_what_was_parted_as_the_list_was_asked_for_is_not_joined_again(there, tmp_path, monkeypatch):  # noqa: F811
    host, _driver, homes = await _two_accounts(there, tmp_path)
    await host.outside.share("fake", True)
    looked, go_on = asyncio.Event(), asyncio.Event()
    real = host.outside._homes

    async def slow(kind: str, way: Any, *, skipped: Any = None) -> Any:
        # The list saw that they share, and is held up before it looks at who is linked.
        monkeypatch.setattr(host.outside, "_homes", real)
        looked.set()
        await go_on.wait()
        return await real(kind, way, skipped=skipped)

    monkeypatch.setattr(host.outside, "_homes", slow)
    joining = asyncio.ensure_future(host.outside._join_late("fake"))
    await looked.wait()
    await host.outside.share("fake", False)
    go_on.set()
    await joining
    assert not any(sharing.is_link(home / "projects") for home in homes)


async def test_where_it_cannot_be_put_on_record_that_they_share_they_do_not(there, tmp_path, monkeypatch):  # noqa: F811
    host, _driver, homes = await _two_accounts(there, tmp_path)

    def full(*_args: Any, **_more: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("utils.file_utils.atomic_write_json", full)
    with pytest.raises(OutsideRefused):
        await host.outside.share("fake", True)
    assert not any(sharing.is_link(home / "projects") for home in homes)


async def _only_one_has(there: Any, tmp_path: Path) -> tuple[Any, Any, str]:  # noqa: F811
    """Two accounts, and a session of long ago that only the first of them has."""
    host, driver, _homes = await _two_accounts(there, tmp_path)
    (first, *_rest) = [account.id for account in await driver.accounts.accounts("fake") if account.id != "own"]
    there[3].put("old", "a", age=60 * 86400.0)
    await host.outside.records.put(
        "fake", first, [there[3].rows["old"]], whole=True, since=None, archived=True, projects={},
    )
    return host, driver, first


async def _old_one(host: Any) -> Any:
    (held,) = (await host.outside.records.listing())["sessions"]
    return held


@pytest.mark.parametrize("answers", [True, False])
async def test_what_only_one_account_had_is_the_users_own_once_they_share(there, tmp_path, answers):  # noqa: F811
    host, _driver, first = await _only_one_has(there, tmp_path)
    there[3].abilities = replace(there[3].abilities, renames=True)
    await host.outside.share("fake", True)
    there[3].refuses = None if answers else OutsideRefused("failed")
    await listed(host)
    held = await _old_one(host)
    # Too old for the list that was asked for, or the list was not had: it is there all the same, and gone on with as before.
    assert (held.missing_since, held.accounts, held.account, held.found_as) == (None, ("own",), first, "own")
    there[3].refuses = None
    assert (await host.outside.rename(held.id, "Another"))[1] and there[3].renamed == [("old", "Another")]


async def test_one_of_an_account_that_was_removed_after_they_shared_is_there_still(there, tmp_path):  # noqa: F811
    host, driver, first = await _only_one_has(there, tmp_path)
    await host.outside.share("fake", True)
    await driver.accounts.remove("fake", first)
    await listed(host)
    held = await _old_one(host)
    assert (held.missing_since, held.accounts, held.account) == (None, ("own",), "own")


async def test_a_linked_account_that_cannot_be_used_just_now_is_not_asked_by_itself(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, _homes = await _two_accounts(there, tmp_path)
    await host.outside.share("fake", True)

    async def refuses(_runtime: str, _account: str) -> Any:
        raise AccountRefused("account_other_person")

    monkeypatch.setattr(driver.accounts, "environment", refuses)
    await listed(host)
    assert list(host.outside._asked) == [("fake", "own")]


@pytest.mark.parametrize("where", ["directory", "link", "book"])
async def test_what_is_the_matter_with_the_accounts_of_one_kind_keeps_no_list_from_being_had(  # noqa: F811
    there, tmp_path, monkeypatch, where,
):
    host, driver, _homes = await _two_accounts(there, tmp_path)
    await host.outside.share("fake", True)
    there[3].put("one", "a")

    async def fails(*_args: Any) -> Any:
        raise PermissionError(13, "denied") if where == "directory" else RuntimeError("broken")

    def cannot_be_looked_at(*_args: Any) -> bool:
        raise PermissionError(13, "denied")

    if where == "link":
        monkeypatch.setattr(sharing, "shares", cannot_be_looked_at)
        # Nor is it said of what was done that it was not.
        assert (await host.outside.share("fake", True))["skipped"] == []
    else:
        monkeypatch.setattr(driver.accounts, "environment" if where == "directory" else "accounts", fails)
    host.outside.refresh(days=30)
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked")
    assert host.outside._refreshing.exception() is None and host.outside._asked_at is not None
    assert {key: asked.state for key, asked in host.outside._asked.items()} == {("fake", "own"): "done"}


async def test_two_kinds_that_are_shared_at_once_are_both_on_record(there, tmp_path, monkeypatch):  # noqa: F811
    from utils import file_utils

    host, driver, _homes = await _two_accounts(there, tmp_path)
    monkeypatch.setattr("nekopower.host.outside.WAYS", {"fake": ("", ""), "other": ("", "")})
    monkeypatch.setitem(host.outside._drivers, "other", driver)
    real = file_utils.atomic_write_json

    async def none(*_args: Any, **_more: Any) -> list[Any]:
        return []

    def slow(path: Any, value: Any, **more: Any) -> None:
        time.sleep(0.3)
        real(path, value, **more)

    monkeypatch.setattr(host.outside, "_homes", none)
    monkeypatch.setattr(host.outside, "_accounts", none)
    monkeypatch.setattr(file_utils, "atomic_write_json", slow)
    await asyncio.gather(host.outside.share("fake", True), host.outside.share("other", True))
    assert set(host.outside._shared()) == {"fake", "other"}


async def test_what_is_had_without_its_program_is_listed_and_read_where_that_is_not_installed(there, monkeypatch):  # noqa: F811
    host, _client, driver, theirs = there
    theirs.put("one", "a")
    monkeypatch.setattr(driver.finder, "look", lambda **_more: (None, None))
    assert (await listed(host))["sessions"] == [] and host.outside._asked == {}
    monkeypatch.setattr(theirs, "alone", lambda _home: True)
    (row,) = (await listed(host))["sessions"]
    assert await host.outside.follow(row["id"])


def _each_its_own(theirs: Any, monkeypatch: Any, **rows: Any) -> None:
    """Have each account listed with its own sessions: ``rows`` gives them, by whose they are."""

    async def lists(place: Any, *, since: Any, **_more: Any) -> Listing:
        had = await rows["asked"](place.account) if "asked" in rows else rows[place.account]
        return Listing(tuple(row for row in had if since is None or (row.updated_at or 0) >= since))

    monkeypatch.setattr(theirs, "list", lists)


@pytest.mark.parametrize("when", ["before", "midway"])
async def test_a_list_asked_for_before_they_shared_says_nothing_of_what_is_there(there, tmp_path, monkeypatch, when):  # noqa: F811
    host, driver, _homes = await _two_accounts(there, tmp_path)
    (first, *_rest) = [account.id for account in await driver.accounts.accounts("fake") if account.id != "own"]
    there[3].put("new", "a")
    row = there[3].rows["new"]
    await host.outside.records.put("fake", first, [row], whole=True, since=None, archived=True, projects={})
    asked, answer = asyncio.Event(), asyncio.Event()
    linking, go_on = threading.Event(), threading.Event()
    real, slowly = sharing.share, when == "midway"

    async def told(account: str) -> list[Any]:
        if account == ("own" if when == "before" else first):
            asked.set()
            await answer.wait()
        # As it was when it was asked; the folder of the first is renamed as it is looked into.
        return []

    def slow(own: Path, home: Path, folders: Any) -> Any:
        linking.set()
        assert not slowly or go_on.wait(20)
        return real(own, home, folders)

    _each_its_own(there[3], monkeypatch, asked=told)
    monkeypatch.setattr(sharing, "share", slow)
    monkeypatch.setattr(driver.accounts, "held", _held_by_nobody)
    host.outside.refresh(days=30)
    await asyncio.wait_for(asked.wait(), 10)
    sharing_now = asyncio.ensure_future(host.outside.share("fake", True))
    await asyncio.to_thread(linking.wait, 20)
    if not slowly:
        await sharing_now
    answer.set()
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked")
    go_on.set()
    await sharing_now
    held = await _old_one(host)
    assert (held.missing_since, held.accounts) == (None, ("own",))
    # And the next look asks anew.
    assert host.outside._asked_at is None


@contextlib.asynccontextmanager
async def _held_by_nobody(_runtime: str, _account: str) -> Any:
    yield


@pytest.mark.parametrize("fails", [False, True])
async def test_what_an_account_goes_on_with_is_looked_for_in_its_own_once_they_are_parted(there, tmp_path, monkeypatch, fails):  # noqa: F811
    host, driver, first = await _only_one_has(there, tmp_path)
    homes = [Path(driver.accounts.points_at("fake", account.id)["FAKE_ACP_ACCOUNT"]) for account in await driver.accounts.accounts("fake") if account.id != "own"]
    await host.outside.share("fake", True)
    assert (await _old_one(host)).found_as == "own"
    real, done = sharing.part, []

    def part(own: Path, home: Path, *more: Any) -> Any:
        if done and fails:
            raise OSError(5, "in use")
        done.append(home)
        return real(own, home, *more)

    monkeypatch.setattr(sharing, "part", part)
    if fails:
        with pytest.raises(OutsideRefused) as refused:
            await host.outside.share("fake", False)
        # What was the account's own for a moment stays beside it, and the user is told where.
        assert [Path(kept).name for kept in refused.value.more["kept"]] == ["projects.parting"]
    else:
        await host.outside.share("fake", False)
    held = await _old_one(host)
    # Where one of them cannot be parted, they share still, all of them, as this is back.
    assert (held.account, held.found_as, held.missing_since) == (first, "own" if fails else first, None)
    assert all(sharing.is_link(home / "projects") is fails for home in homes)
    await listed(host)
    assert (await _old_one(host)).found_as == ("own" if fails else first)


@pytest.mark.parametrize("stuck", ["another account", "another folder", "another folder, and the disk is full"])
async def test_where_they_cannot_be_parted_it_is_told_what_was_written_for_that_while_and_is_not_with_the_others(  # noqa: F811
    there, tmp_path, monkeypatch, stuck,
):
    host, driver, first = await _only_one_has(there, tmp_path)
    there[3].shared_folders = ("projects", "todos")
    shared = tmp_path / "own-home" / "projects" / "old.jsonl"
    shared.parent.mkdir(parents=True)
    shared.write_text("as it was\n", encoding="utf-8")
    await host.outside.share("fake", True)
    mine = Path(driver.accounts.points_at("fake", first)["FAKE_ACP_ACCOUNT"]) / "projects"
    real, rename, done = sharing.part, os.rename, []

    def in_use() -> None:
        # A terminal the host knows nothing of: the first has its own by now.
        (mine / "old.jsonl").write_text("not what the others have\n", encoding="utf-8")
        if stuck.endswith("full"):
            (mine / "below").mkdir()
            (mine / "below" / "new.jsonl").write_text("nowhere else\n", encoding="utf-8")
            monkeypatch.setattr(sharing.shutil, "copyfileobj", full)
        raise PermissionError(13, "in use")

    def full(*_what: Any) -> None:
        raise OSError(28, "No space left on device")

    def part(own: Path, home: Path, *more: Any) -> Any:
        if done and stuck == "another account":
            in_use()
        done.append(home)
        return real(own, home, *more)

    def renamed(one: Any, other: Any) -> None:
        if stuck.startswith("another folder") and str(one).endswith(".parting") and Path(other).name == "todos":
            in_use()
        rename(one, other)

    monkeypatch.setattr(sharing, "part", part)
    monkeypatch.setattr(sharing.os, "rename", renamed)
    answer = await there[1].post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": False})
    told = answer.json()["detail"]
    assert (answer.status_code, told["code"], told["differing"]) == (409, "outside_in_use", ["old.jsonl"])
    left = ["projects.parting"] if stuck.startswith("another folder") else ["projects.parting", "todos.parting"]
    assert told["partly"] == ([str(mine.with_name("projects.parting"))] if stuck.endswith("full") else [])
    assert sorted(told["kept"]) == [str(mine.with_name(name)) for name in left] and "parting" not in told["message"]
    assert shared.read_text(encoding="utf-8") == "as it was\n"
    assert (mine.with_name("projects.parting") / "old.jsonl").read_text(encoding="utf-8") == "not what the others have\n"


async def test_a_disk_without_links_is_not_a_program_that_has_something_open(there, tmp_path, monkeypatch):  # noqa: F811
    _host, _driver, homes = await _two_accounts(there, tmp_path)

    def refused(*_paths: Any) -> None:
        raise OSError(1, "Incorrect function")

    monkeypatch.setattr(sharing, "_link", refused)
    answer = await there[1].post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": True})
    told = answer.json()["detail"]
    assert (answer.status_code, told["code"]) == (409, "outside_no_links") and "Incorrect function" in told["message"]
    assert not any(sharing.is_link(home / "projects") for home in homes)


async def test_those_that_lead_to_where_the_users_own_were_before_are_not_said_to_be_parted(there, tmp_path):  # noqa: F811
    host, driver, homes = await _two_accounts(there, tmp_path)
    before, now = tmp_path / "own-home" / "projects", tmp_path / "own-home-now" / "projects"
    await host.outside.share("fake", True)
    (before / "said.jsonl").write_text("1\n", encoding="utf-8")
    # The host is started with another directory of the user's own: the links lead to the one before.
    there[3].home_folder = str(now.parent)

    async def switched(on: bool) -> Any:
        answer = await there[1].post("/console/outside/share", headers=HEADERS, json={"runtime": "fake", "on": on})
        assert answer.status_code == 200
        return answer.json()

    assert (await switched(False))["elsewhere"] == ["one", "two"]
    assert all(os.path.realpath(home / "projects") == os.path.realpath(before) for home in homes)
    # It is off all the same, or the user could not do what they are told helps: share them once more.
    assert "fake" not in host.outside._shared()
    assert (await switched(True))["elsewhere"] == []
    assert all(os.path.realpath(home / "projects") == os.path.realpath(now) for home in homes)
    # Only of one that is linked elsewhere it is said, and the others are parted.
    sharing._unlink(homes[0] / "projects")
    sharing._link(before, homes[0] / "projects")
    assert (await switched(False))["elsewhere"] == ["one"]
    assert [sharing.is_link(home / "projects") for home in homes] == [True, False]
    assert (before / "said.jsonl").read_text(encoding="utf-8") == "1\n"


@pytest.mark.parametrize("late", [False, True])
async def test_an_account_is_let_go_of_only_once_it_is_on_record_whose_its_sessions_are(there, tmp_path, monkeypatch, late):  # noqa: F811
    host, driver, first = await _only_one_has(there, tmp_path)
    real, removing = host.outside._settled, []

    async def slow(kind: str, way: Any, **more: Any) -> Any:
        if not removing and any(sharing.is_link(home / "projects") for _name, _own, home in await host.outside._homes(kind, way)):
            removing.append(asyncio.ensure_future(driver.accounts.remove("fake", first)))
            await asyncio.sleep(0.2)
            assert not removing[0].done()
        return await real(kind, way, **more)

    monkeypatch.setattr(host.outside, "_settled", slow)
    if late:
        (tmp_path / "own-home").mkdir(exist_ok=True)
        monkeypatch.setattr(host.outside, "_shared", lambda: frozenset({"fake"}))
        await host.outside._join_late("fake")
    else:
        await host.outside.share("fake", True)
    await removing[0]
    await listed(host)
    held = await _old_one(host)
    assert (held.missing_since, held.accounts, held.account) == (None, ("own",), "own")


async def test_a_folder_that_may_not_be_looked_into_keeps_no_other_kind_from_being_asked(there, monkeypatch):  # noqa: F811
    host, _client, driver, theirs = there
    other = type(theirs)()
    other.put("one", "a")
    unfit = AcpUnavailable("runtime_too_old")
    unfit.code = "runtime_too_old"

    def denied(_home: Any) -> bool:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(theirs, "alone", denied)
    monkeypatch.setattr(other, "alone", lambda _home: True)
    monkeypatch.setattr("nekopower.host.outside.WAYS", {"fake": ("", ""), "other": ("", "")})
    monkeypatch.setattr(host.outside, "_ways_of", lambda kind, _talks: theirs if kind == "fake" else other)
    monkeypatch.setitem(host.outside._drivers, "other", driver)
    monkeypatch.setattr(driver.finder, "look", lambda **_more: (None, unfit))
    await listed(host)
    states = {key[0]: (asked.state, asked.code) for key, asked in host.outside._asked.items()}
    assert states == {"fake": ("failed", "failed"), "other": ("done", "")}
    # Why there is no program for the rest is said as it is.
    assert (await host.outside._place("other", "own")).unfit[0] == "too_old"


async def test_one_is_not_renamed_as_another_account_while_it_is_at_work(there, tmp_path, monkeypatch):  # noqa: F811
    host, _driver, _first = await _only_one_has(there, tmp_path)
    there[3].abilities = replace(there[3].abilities, renames=True, archives=True)
    held, busy = await _old_one(host), True

    async def under_way(_id: str) -> bool:
        return busy

    monkeypatch.setattr(host.outside.records, "under_way", under_way)
    # As itself: its own program knows what it has open.
    assert (await host.outside.rename(held.id, "One"))[1]
    await host.outside.share("fake", True)
    for change in (host.outside.rename(held.id, "Two"), host.outside.archive(held.id, True)):
        with pytest.raises(OutsideRefused) as refused:
            await change
        assert refused.value.code == "in_use"
    busy = False
    assert (await host.outside.rename(held.id, "Three"))[1]
    assert there[3].renamed == [("old", "One"), ("old", "Three")]


async def test_one_that_is_not_found_while_folders_change_hands_is_not_taken_for_gone(there):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    (row,) = (await listed(host))["sessions"]
    del theirs.rows["one"]
    for changing in (True, False):
        async with host.outside._sharing.setdefault("fake", asyncio.Lock()) if changing else contextlib.nullcontext():
            with pytest.raises(OutsideRefused):
                await host.outside.follow(row["id"])
        assert ((await host.outside.records.get(row["id"])).missing_since is None) is changing


async def test_an_account_that_waited_its_turn_as_they_shared_is_not_taken_for_whose_they_are(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, _homes = await _two_accounts(there, tmp_path)
    there[3].put("mine", "a")
    asked, answer = [], asyncio.Event()

    async def told(account: str) -> list[Any]:
        asked.append(account)
        if len(asked) <= 2:
            await answer.wait()
        # By the time the last of them is asked, all of them have the same.
        return [there[3].rows["mine"]]

    _each_its_own(there[3], monkeypatch, asked=told)
    monkeypatch.setattr(driver.accounts, "held", _held_by_nobody)
    host.outside.refresh(days=30)
    await wait_until(lambda: len(asked) == 2, what="two of the three being asked")
    await host.outside.share("fake", True)
    answer.set()
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked")
    assert (await host.outside.records.listing())["sessions"] == [] and host.outside._asked_at is None
    await listed(host)
    held = await _old_one(host)
    assert (held.account, held.accounts) == ("own", ("own",))


async def test_a_list_that_came_as_sharing_was_tried_in_vain_is_asked_for_again(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, _homes = await _two_accounts(there, tmp_path)
    looking, look_on = asyncio.Event(), asyncio.Event()
    answers = {"own": asyncio.Event(), "rest": asyncio.Event()}

    async def told(account: str) -> list[Any]:
        await answers["own" if account == "own" else "rest"].wait()
        return []

    async def working(_kind: str) -> bool:
        looking.set()
        await look_on.wait()
        return True

    _each_its_own(there[3], monkeypatch, asked=told)
    monkeypatch.setattr(driver.accounts, "held", _held_by_nobody)
    monkeypatch.setattr(host.outside, "_working", working)
    host.outside.refresh(days=30)
    await wait_until(lambda: any(asked.state == "asking" for asked in host.outside._asked.values()), what="the first being asked")
    sharing_now = asyncio.ensure_future(host.outside.share("fake", True))
    await looking.wait()
    answers["own"].set()
    await wait_until(lambda: host.outside._asked["fake", "own"].state == "waiting", what="what came meanwhile being void")
    look_on.set()
    with pytest.raises(OutsideRefused):
        await sharing_now
    answers["rest"].set()
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked")
    assert host.outside._asked_at is None


async def test_all_there_is_is_asked_for_where_the_user_wants_all(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    most = []

    async def lists(_place: Any, *, limit: int, **_more: Any) -> Listing:
        most.append(limit)
        return Listing(())

    monkeypatch.setattr(theirs, "list", lists)
    await listed(host, days=30)
    await listed(host, days=None)
    assert most == [nekopower_settings.OUTSIDE_LIST_MAX, 0]


async def test_whose_they_are_is_put_on_record_to_its_end_though_nobody_waits_for_it(there, tmp_path, monkeypatch):  # noqa: F811
    host, _driver, _first = await _only_one_has(there, tmp_path)
    real, settling, go_on = host.outside._settled, asyncio.Event(), asyncio.Event()

    async def slow(*args: Any, **more: Any) -> Any:
        settling.set()
        await go_on.wait()
        return await real(*args, **more)

    monkeypatch.setattr(host.outside, "_settled", slow)
    sharing_now = asyncio.ensure_future(host.outside.share("fake", True))
    await settling.wait()
    sharing_now.cancel()
    await asyncio.sleep(0.05)
    assert not sharing_now.done() and host.outside._sharing["fake"].locked()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await sharing_now
    assert (await _old_one(host)).accounts == ("own",)


@pytest.mark.parametrize("alone", [False, True])
async def test_one_whose_program_is_too_old_is_refused_before_anything_is_begun(there, tmp_path, monkeypatch, alone):  # noqa: F811
    host, client, driver, theirs, session = await begun(there, tmp_path)
    unfit = AcpUnavailable("runtime_too_old")
    unfit.code = "runtime_too_old"
    monkeypatch.setattr(driver.finder, "look", lambda **_more: (None, unfit))
    monkeypatch.setattr(theirs, "alone", lambda _home: alone)
    answer = await say(client, session, "!say fine")
    assert answer.status_code != 200 and "outside_too_old" in answer.text
    assert (await host.outside.records.get(session)).continued_at is None


async def test_one_gone_on_with_has_the_same_name_in_the_list_and_as_it_is_open(there, tmp_path):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.abilities = replace(theirs.abilities, renames=True)

    async def names() -> tuple[str, str, str]:
        held, open_ = await host.outside.records.get(session), await host.ledger.get_session(session)
        (agent,) = await host.ledger.run(
            lambda conn: conn.execute("SELECT name FROM agents WHERE id = ?", (open_.agent_id,)).fetchone()
        )
        return held.shown_title, open_.name, agent

    assert await names() == ("Fix the shop",) * 3
    # Renamed in the list.
    await client.patch(f"/console/outside/{session}", headers=HEADERS, json={"title": "Mend it"})
    assert await names() == ("Mend it",) * 3
    # Where it is open.
    answer = await client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": "Mend  all"})
    assert (answer.status_code, answer.json()["name"], answer.json()["changed"]) == (200, "Mend all", True)
    assert await names() == ("Mend all",) * 3 and theirs.renamed == [("theirs-1", "Mend it"), ("theirs-1", "Mend all")]
    # In its own program, as the next list has it.
    theirs.rows["theirs-1"] = replace(theirs.rows["theirs-1"], title="Another")
    cursor = await host.ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])
    await listed(host)
    assert await names() == ("Another",) * 3
    told = await host.ledger.run(lambda conn: [
        row["type"] for row in conn.execute("SELECT type FROM events WHERE rowid > ? AND type = 'session_changed'", (cursor,))
    ])
    assert told == ["session_changed"]
    # What a long one is cut to is its own already, and no other's.
    for title in ("n" * 65, "n" * 70):
        await host.outside.rename(session, title)
        assert await names() == (title, "n" * 64, "n" * 64)
    theirs.rows["theirs-1"] = replace(theirs.rows["theirs-1"], title="Another")
    await listed(host)
    # Listed again, nothing of it changes.
    await listed(host)
    assert await names() == ("Another",) * 3

    async def refuses(*_args: Any) -> None:
        raise OutsideRefused("in_use", "open elsewhere")

    theirs.rename = refuses
    answer = await client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": "Not so"})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "outside_in_use")
    assert await names() == ("Another",) * 3


@pytest.mark.parametrize("by", ["host", "program"])
async def test_where_there_are_too_many_to_have_them_all_the_latest_are_listed(there, monkeypatch, by):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    theirs.put("old", "b")
    await listed(host, days=None)
    theirs.put("new", "c")

    async def lists(_place: Any, *, limit: int, **_more: Any) -> Listing:
        if not limit:
            if by == "program":
                raise OutsideRefused("timeout")
            await asyncio.sleep(30)
        return Listing((theirs.rows["new"], theirs.rows["one"]))

    monkeypatch.setattr(theirs, "list", lists)
    monkeypatch.setattr("nekopower.host.outside._WHOLE_PLACE_SECONDS", 0.05)
    told = await listed(host, days=None)
    assert [(place["state"], place["code"]) for place in told["places"]] == [("failed", "timeout")]
    # Which ones are not among them says nothing of those.
    assert [row["missing"] for row in told["sessions"]] == [False, False, False]


async def test_the_title_the_user_wrote_on_the_card_is_the_users_whatever_it_is_called_there(there, tmp_path):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.abilities = replace(theirs.abilities, renames=True)

    async def card() -> tuple[str, str, str]:
        kept = await host.ledger.get_session(session)
        return kept.name, kept.title, kept.title_by

    async def called_there(title: str) -> None:
        theirs.rows["theirs-1"] = replace(theirs.rows["theirs-1"], title=title)
        await listed(host)

    await called_there("Named by it")
    assert await card() == ("Named by it", "Named by it", "creator")
    # A name the user gives is the user's on the card as well, and goes along when the user gives another.
    for name in ("Mine", "Mine too"):
        await client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": name})
        assert await card() == (name, name, "user")
    await called_there("Named again")
    assert await card() == ("Named again", "Mine too", "user")
    # It came with a name and was not written for itself: it goes along with the next all the same.
    await host.outside.rename(session, "Mine again")
    assert await card() == ("Mine again", "Mine again", "user")
    await host.ledger.write_card(session, by="user", title="What I wrote")
    await called_there("And again")
    assert await card() == ("And again", "What I wrote", "user")
    await host.outside.rename(session, "In the list")
    assert await card() == ("In the list", "What I wrote", "user")


async def test_a_name_another_has_is_refused_before_anything_is_renamed_there(there, tmp_path):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.abilities = replace(theirs.abilities, renames=True)
    mine = await host.ledger.get_session(session)
    await host.ledger.create_session(lanlan_name=mine.lanlan_name, kind="single", name="Shop")

    async def rename(name: str) -> Any:
        return await client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": name})

    answer = await rename("Shop")
    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "name_taken")
    assert theirs.renamed == [] and (await host.ledger.get_session(session)).name == mine.name
    # One that is not cut, as it is not that of an ordinary one.
    assert (await rename("n" * 60)).json()["name"] == "n" * 60


async def test_one_that_is_called_otherwise_in_another_account_keeps_its_name(there, tmp_path):  # noqa: F811
    host, _client, _driver, theirs, session = await gone_on(there, tmp_path)
    row, records = theirs.rows["theirs-1"], host.outside.records

    async def told(account: str, title: str, archived: bool) -> str:
        await records.put(
            "fake", account, [replace(row, title=title, archived=archived)], whole=False, since=None, archived=True, projects={},
        )
        held = await records.get(session)
        assert held.title == (await host.ledger.get_session(session)).name and not held.archived
        return held.title

    for _again in range(2):
        assert await told("own", "As it is here", False) == "As it is here"
        assert await told("acct-x", "As it is there", True) == "As it is here"


async def test_one_without_a_title_keeps_its_name_too(there, tmp_path):  # noqa: F811
    host, _client, _driver, theirs, session = await gone_on(there, tmp_path)
    row, records = theirs.rows["theirs-1"], host.outside.records
    await records.update(session, title="", first_words="Fix it")
    # (What was changed from here just now is not taken from a list: that is not what this is about.)
    records._touched.clear()

    async def told(account: str, title: str, archived: bool) -> tuple[str, bool]:
        await records.put(
            "fake", account, [replace(row, title=title, first_words="Fix it", archived=archived)], whole=False, since=None,
            archived=True, projects={},
        )
        held = await records.get(session)
        assert held.shown_title == (await host.ledger.get_session(session)).name
        return held.shown_title, held.archived

    assert await told("acct-x", "Other", True) == ("Fix it", False)
    assert await told("own", "Mine", False) == ("Mine", False)


@pytest.mark.parametrize("on", [True, False])
async def test_that_they_share_is_on_record_as_it_is_though_nobody_waits_for_it(there, tmp_path, monkeypatch, on):  # noqa: F811
    from utils import file_utils

    host, _driver, homes = await _two_accounts(there, tmp_path)
    if not on:
        await host.outside.share("fake", True)
        # (Another kind does too, so there is something to write.)
        (host.outside._state_dir() / "outside-shared.json").write_text('["fake", "other"]', encoding="utf-8")
    real, writing, go_on = file_utils.atomic_write_json, threading.Event(), threading.Event()

    def slow(path: Any, value: Any, **more: Any) -> None:
        writing.set()
        assert go_on.wait(20)
        real(path, value, **more)

    monkeypatch.setattr(file_utils, "atomic_write_json", slow)
    changing = asyncio.ensure_future(host.outside.share("fake", on))
    await asyncio.to_thread(writing.wait, 20)
    changing.cancel()
    await asyncio.sleep(0.05)
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await changing
    # Either way it is one thing: nothing was linked yet as the first was given up, and the other was done.
    assert "fake" not in host.outside._shared() and not any(sharing.is_link(home / "projects") for home in homes)


async def test_what_is_said_there_as_it_was_read_is_not_passed_over(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.abilities = replace(theirs.abilities, reads_quietly=False)
    theirs.put("one", "a")
    (row,) = (await listed(host))["sessions"]
    assert await host.outside.follow(row["id"])
    reads, bumps, read, says = [], 0, theirs.read, True

    async def loud(place: Any, about: Any) -> Any:
        nonlocal bumps
        reads.append(await read(place, about))
        bumps += 1
        if says and len(reads) == 1:
            theirs.say("one", "just then")
        return reads[-1]

    async def stamp(_place: Any, _about: Any) -> str:
        return f"{len(theirs.turns['one'])}:{bumps}"

    monkeypatch.setattr(theirs, "read", loud)
    monkeypatch.setattr(theirs, "stamp", stamp)
    # Nothing new was in what was read; what was said right after is there the next time.
    assert not await host.outside.follow(row["id"])
    assert await host.outside.follow(row["id"])
    # That it looks changed whenever it is read is no reason to read it for ever.
    assert not await host.outside.follow(row["id"])
    many = len(reads)
    assert not await host.outside.follow(row["id"]) and len(reads) == many
    # But that may be because something was said there as it was read last: the user is shown it as they open it.
    theirs.say("one", "at the very end")
    held = await host.outside.records.get(row["id"])
    await host.outside.records.note(row["id"], stamp=await stamp(None, None))
    assert held.mark["unsure"] and not await host.outside.follow(row["id"])
    await host.outside.open(row["id"])
    assert said(await host.journal.entries(row["id"]))[-2:] == ["at the very end", "re: at the very end"]


async def test_one_that_looks_changed_only_the_first_time_it_is_read_is_read_no_more_for_that(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.abilities = replace(theirs.abilities, reads_quietly=False)
    theirs.put("one", "a")
    (row,) = (await listed(host))["sessions"]
    assert await host.outside.follow(row["id"])
    reads, read = [], theirs.read

    async def loud(place: Any, about: Any) -> Any:
        reads.append(about)
        return await read(place, about)

    async def stamp(_place: Any, _about: Any) -> str:
        return f"{len(theirs.turns['one'])}:{min(len(reads), 1)}"

    monkeypatch.setattr(theirs, "read", loud)
    monkeypatch.setattr(theirs, "stamp", stamp)
    assert not await host.outside.follow(row["id"]) and len(reads) == 2
    # Nothing was said meanwhile, and that is known: not even opened it is read again.
    await host.outside.open(row["id"])
    assert len(reads) == 2 and "unsure" not in (await host.outside.records.get(row["id"])).mark


async def test_what_was_read_is_kept_though_it_cannot_be_read_once_more(there, monkeypatch):  # noqa: F811
    host, _client, _driver, theirs = there
    theirs.abilities = replace(theirs.abilities, reads_quietly=False)
    theirs.put("one", "a")
    (row,) = (await listed(host))["sessions"]
    assert await host.outside.follow(row["id"])
    reads, read = [], theirs.read

    async def once(place: Any, about: Any) -> Any:
        reads.append(about)
        if len(reads) == 2:
            raise OutsideRefused("timeout")
        return await read(place, about)

    async def stamp(_place: Any, _about: Any) -> str:
        return str(len(reads))

    monkeypatch.setattr(theirs, "read", once)
    monkeypatch.setattr(theirs, "stamp", stamp)
    assert not await host.outside.follow(row["id"])
    # It is looked at again the next time.
    assert (await host.outside.records.get(row["id"])).stamp == "" and len(reads) == 2
    assert not await host.outside.follow(row["id"]) and len(reads) > 2


async def test_a_ledger_of_an_earlier_build_of_this_gets_the_column_added_since(tmp_path):
    from nekopower.host.ledger import Ledger

    first = Ledger(tmp_path / "ledger.db")
    await first.run(lambda conn: conn.execute("ALTER TABLE outside_sessions DROP COLUMN card_title"))
    await first.close()
    again = Ledger(tmp_path / "ledger.db")
    try:
        names = await again.run(lambda conn: [row[1] for row in conn.execute("PRAGMA table_info(outside_sessions)")])
    finally:
        await again.close()
    assert "card_title" in names


@pytest.mark.parametrize("why", ["said", "said after more", "timeout", "gone"])
async def test_what_is_said_there_just_as_ours_begins_is_not_taken_for_ours(there, tmp_path, monkeypatch, why):  # noqa: F811
    host, client, _driver, theirs, session = await begun(there, tmp_path)
    # It does not say when each turn began, and looks changed once it was read.
    theirs.abilities = replace(theirs.abilities, reads_quietly=False, timed=False)

    def says(text: str) -> None:
        theirs.say("theirs-1", text)
        turn = theirs.turns["theirs-1"][-1]
        items = tuple(replace(item, at=None) for item in turn.items)
        theirs.turns["theirs-1"][-1] = replace(turn, items=items, at=None, ended_at=None)

    await host.outside.open(session)
    while await host.outside.follow(session):
        pass
    real, reads = theirs.read, []

    async def read(place: Any, about: Any) -> Any:
        reads.append(about)
        if len(reads) == 2 and not why.startswith("said"):
            raise OutsideRefused(why)
        told = await real(place, about)
        if len(reads) == 1:
            says("said in the terminal just then")
        return told

    async def stamp(_place: Any, _about: Any) -> str:
        return f"{len(theirs.turns['theirs-1'])}:{min(len(reads), 1)}"

    monkeypatch.setattr(theirs, "read", read)
    monkeypatch.setattr(theirs, "stamp", stamp)
    if why == "said after more":
        says("said in the terminal before")
    # (What was read last was read by another stamp.)
    await host.outside.records.note(session, stamp="")
    host.outside._read_at.clear()
    answer = await say(client, session, "!say fine")
    if why == "gone":
        assert answer.status_code != 200 and "outside_gone" in answer.text
        return
    says("!say fine")
    await over(host, answer)
    await settled(host)
    while await host.outside.follow(session):
        pass
    told = said(await host.journal.entries(session))
    assert told.count("said in the terminal just then") == 1 and told.count("!say fine") == 1


async def test_the_users_rules_for_the_task_agents_are_not_told_to_a_session_of_the_users_own(there, tmp_path):  # noqa: F811
    host, client, driver, theirs, session = await begun(there, tmp_path)
    await host.space.write_rules("ALWAYS ANSWER IN FRENCH")
    # Neither as it is taken up, nor in what is said to it after that.
    for number, text in enumerate(("!say fine", "!say fine as well")):
        answer = await say(client, session, text)
        theirs.say("theirs-1", text)
        assert (await over(host, answer)).status == "done"
        await settled(host)
        assert prompts(driver)[number:] == [text]


@pytest.mark.parametrize("on_record", [True, False])
async def test_where_the_host_went_away_as_they_were_being_linked_the_next_list_sees_it_through(there, tmp_path, monkeypatch, on_record):  # noqa: F811
    host, driver, homes = await _two_accounts(there, tmp_path)
    there[3].put("mine", "a")
    # The first is linked, and the second is not: with the switch on record, and as an earlier build left it.
    sharing.share(tmp_path / "own-home", homes[0], ("projects",))
    if on_record:
        host.outside._state_dir().mkdir(parents=True, exist_ok=True)
        (host.outside._state_dir() / "outside-shared.json").write_text('["fake"]', encoding="utf-8")
    (first, _second) = [account.id for account in await driver.accounts.accounts("fake") if account.id != "own"]
    asked = []

    async def told(account: str) -> list[Any]:
        asked.append(account)
        return [there[3].rows["mine"]] if account in ("own", first) else []

    _each_its_own(there[3], monkeypatch, asked=told)
    await listed(host)
    # What it has is the user's own: it is not asked for it, and has none of it to its name.
    assert first not in asked and (await _old_one(host)).accounts == ("own",)
    assert [sharing.is_link(home / "projects") for home in homes] == [True, on_record]


async def test_that_they_share_is_on_record_before_anything_is_linked(there, tmp_path, monkeypatch):  # noqa: F811
    host, _driver, _homes = await _two_accounts(there, tmp_path)
    real, seen = sharing.share, []

    def share(*args: Any) -> Any:
        seen.append("fake" in host.outside._shared())
        return real(*args)

    monkeypatch.setattr(sharing, "share", share)
    await host.outside.share("fake", True)
    assert seen == [True, True]


async def test_a_later_copy_in_another_account_is_no_reason_for_this_one_to_tell_of_its_own(there):  # noqa: F811
    host, _client, _driver, theirs = there
    records, now = host.outside.records, time.time()
    theirs.put("one", "a")
    row = theirs.rows["one"]

    async def told(account: str, *ages: float, days: float | None = None) -> None:
        rows = [replace(row, updated_at=now - age * 86400) for age in ages]
        since = now - days * 86400 if days else None
        await records.put("fake", account, rows, whole=True, since=since, archived=True, projects={})

    await told("acct-a", 40)
    await told("acct-b", 1)
    # Asked for the last 30 days, the first has nothing to tell, and has its copy all the same.
    await told("acct-a", days=30)
    held = await _old_one(host)
    assert (held.account, held.accounts) == ("acct-a", ("acct-a", "acct-b")) and held.updated_at == now - 86400
    # The other one, of which it would have to be told, is gone where it is not.
    await told("acct-b", days=30)
    assert (await _old_one(host)).accounts == ("acct-a",)
    await told("acct-a")
    assert (await _old_one(host)).missing_since is not None


async def test_where_it_is_not_known_when_an_account_changed_its_copy_that_is_left_to_it(there):  # noqa: F811
    host, _client, _driver, theirs = there
    records, now = host.outside.records, time.time()
    theirs.put("one", "a")
    for account in ("acct-a", "acct-b"):
        await records.put("fake", account, [theirs.rows["one"]], whole=True, since=None, archived=True, projects={})
    # As a ledger has it that was written before that was noted of each.
    held = await _old_one(host)
    await records.note(held.id, times="{}")
    await records.put("fake", "acct-a", [], whole=True, since=now - 30 * 86400, archived=True, projects={})
    held = await _old_one(host)
    assert (held.account, held.accounts) == ("acct-a", ("acct-a", "acct-b"))
    # Asked for all there is, it would have been told of.
    await records.put("fake", "acct-a", [], whole=True, since=None, archived=True, projects={})
    assert (await _old_one(host)).accounts == ("acct-b",)
    # In one account alone it is that one's time.
    await records.note(held.id, times="{}")
    await records.put("fake", "acct-b", [], whole=True, since=now - 30 * 86400, archived=True, projects={})
    assert (await _old_one(host)).missing_since is not None


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("removed", [True, False])
async def test_once_it_is_in_one_account_alone_it_is_as_old_as_it_is_there(there, known, removed):  # noqa: F811
    host, _client, _driver, theirs = there
    records, now, day = host.outside.records, time.time(), 86400
    theirs.put("one", "a")
    row = theirs.rows["one"]

    async def told(account: str, *ages: float, days: float | None = None) -> None:
        rows = [replace(row, updated_at=now - age * day) for age in ages]
        since = now - days * day if days else None
        await records.put("fake", account, rows, whole=True, since=since, archived=True, projects={})

    await told("acct-a", 1)
    await told("acct-b", 40)
    if not known:
        # As a ledger has it that was written before that was noted of each.
        await records.note((await _old_one(host)).id, times="{}")
    if removed:
        await records.settle_accounts("fake", there=frozenset({"own", "acct-b"}), linked=frozenset(), own="own")
    else:
        await told("acct-a")
    held = await _old_one(host)
    assert held.accounts == ("acct-b",) and held.updated_at == (now - 40 * day if known else None)
    # It has not to be among those of the last 30 days, and is there.
    await told("acct-b", days=30)
    assert (await _old_one(host)).missing_since is None
    await told("acct-b", 40)
    assert (await _old_one(host)).updated_at == now - 40 * day
    await told("acct-b")
    assert (await _old_one(host)).missing_since is not None


async def test_the_whole_name_the_user_gives_is_taken_though_it_is_called_that_there_already(there, tmp_path):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.abilities = replace(theirs.abilities, renames=True)
    long = "n" * 60
    theirs.rows["theirs-1"] = replace(theirs.rows["theirs-1"], title=long)
    await listed(host)
    assert (await host.ledger.get_session(session)).name == "n" * 40
    answer = await client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": long})
    assert (answer.json()["name"], answer.json()["changed"]) == (long, True)
    # What else is changed of it leaves its name alone.
    await host.outside.hide(session, True)
    assert (await host.ledger.get_session(session)).name == long


async def test_two_are_not_given_one_name_at_once(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, _driver, theirs, session = await gone_on(there, tmp_path)
    theirs.abilities = replace(theirs.abilities, renames=True)
    mine = await host.ledger.get_session(session)
    ordinary = await host.ledger.create_session(lanlan_name=mine.lanlan_name, kind="single", name="Scout")
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow(_place: Any, _listed: Any, _title: str) -> None:
        asked.set()
        await answer.wait()

    monkeypatch.setattr(theirs, "rename", slow)
    first = asyncio.ensure_future(client.post(f"/console/familiars/{session}/rename", headers=HEADERS, json={"name": "Shop"}))
    await asked.wait()
    second = await client.post(f"/console/familiars/{ordinary.id}/rename", headers=HEADERS, json={"name": "Shop"})
    assert (second.status_code, second.json()["detail"]["code"]) == (409, "name_taken")
    # Of another character it is another name.
    others = await host.ledger.create_session(lanlan_name="Another", kind="single", name="Scout")
    third = await client.post(f"/console/familiars/{others.id}/rename", headers=HEADERS, json={"name": "Shop"})
    assert (third.status_code, third.json()["name"]) == (200, "Shop")
    answer.set()
    assert (await first).json()["name"] == "Shop"
    again = await client.post(f"/console/familiars/{ordinary.id}/rename", headers=HEADERS, json={"name": "Shop 2"})
    assert again.status_code == 200


async def _notes(host: Any, sessions: list[str], enough: Any) -> list[Any]:
    """What a page that follows these is told once something was done (``enough`` does it, and says when that is all)."""
    hub = await host.journal_hub()
    listener, notes = await hub.connect(sessions, None), []
    try:
        # What is told of whatever was done before comes first, and says how things are by then.
        while await listener.next(0.5) is not None:
            pass
        done = await enough()
        until = time.monotonic() + 10
        while not done(notes):
            assert time.monotonic() < until, [note.event for note in notes]
            note = await listener.next(0.5)
            if note is not None:
                notes.append(note)
    finally:
        hub.disconnect(listener)
    return notes


async def test_what_is_said_there_moves_its_row_among_the_hosts_own_as_well(there, tmp_path):  # noqa: F811
    host, _client, _driver, theirs, session = await gone_on(there, tmp_path)
    (commission,) = await host.ledger.select(session_id=session)
    # The last that comes of what was done in it here: that moves its row as well.
    async with asyncio.timeout(10):
        while not [event for event in await host.ledger.events(commission.id) if event.type == "review"]:
            await asyncio.sleep(0.05)

    async def more() -> Any:
        theirs.say("theirs-1", "from the terminal", at=time.time() + 60)
        await host.outside.follow(session)
        (last,) = await host.ledger.run(lambda conn: conn.execute(
            "SELECT MAX(rowid) FROM events WHERE commission_id = ?", (f"outside:{session}",)
        ).fetchone())
        # (It may be told of for another reason as well, as it was before that.)
        return lambda notes: any(
            row["id"] == session and row["rev"] >= last for note in notes if note.event == "sessions" for row in note.data["sessions"]
        )

    notes = await _notes(host, [session], more)
    assert any(note.event == "outside" and note.data.get("session") == session for note in notes)


async def test_a_page_is_told_what_is_written_with_how_often_it_was(there, monkeypatch):  # noqa: F811
    host, client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.open(session)
    for name, path in (("outline", "journal/outline"), ("page", "journal"), ("changes", "journal?since=0")):
        real, times = getattr(host.journal, name), []

        async def meanwhile(*args: Any, _real: Any = real, _times: list[Any] = times, **more: Any) -> Any:
            _times.append(args)
            if len(_times) == 1:
                # Its program had it begin anew, once how often it did was looked at.
                theirs.turns["one"] = [replace(each, key=f"{name}-{each.key}") for each in theirs.turns["one"]]
                await host.outside.records.note(session, stamp="")
                await host.outside.follow(session)
            return await _real(*args, **more)

        monkeypatch.setattr(host.journal, name, meanwhile)
        answer = (await client.get(f"/console/sessions/{session}/{path}", headers=HEADERS)).json()
        assert answer["epoch"] == (await host.outside.records.get(session)).epoch and len(times) == 2


@pytest.mark.parametrize("path", ["journal/outline", "journal", "journal?since=0"])
async def test_one_that_is_written_anew_each_time_it_is_read_is_to_be_asked_for_again(there, monkeypatch, path):  # noqa: F811
    host, client, _driver, theirs = there
    theirs.put("one", "a")
    session = (await listed(host))["sessions"][0]["id"]
    await host.outside.open(session)
    records, times = host.outside.records, []
    real = records.get

    async def another(outside_id: str) -> Any:
        times.append(outside_id)
        held = await real(outside_id)
        return replace(held, epoch=len(times))

    monkeypatch.setattr(records, "get", another)
    answer = await client.get(f"/console/sessions/{session}/{path}", headers=HEADERS)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "journal_changing")
    monkeypatch.setattr(records, "get", real)
    assert (await client.get(f"/console/sessions/{session}/{path}", headers=HEADERS)).status_code == 200


async def test_a_page_on_another_computer_is_told_nothing_of_one_gone_on_with(there, tmp_path, monkeypatch):  # noqa: F811
    host, client, _driver, _theirs, session = await gone_on(there, tmp_path)
    mine = await host.ledger.create_session(name="Scout", lanlan_name="Lan", kind="single")
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: True)
    rows = (await client.get("/console/sessions", headers=HEADERS)).json()["sessions"]
    assert [row["id"] for row in rows] == [mine.id]
    looked, notes = [], asyncio.Queue()

    async def looked_at(sessions: Any) -> None:
        looked.append(list(sessions))

    class Listener:
        async def next(self, _seconds: float) -> Any:
            return await notes.get()

    hub = await host.journal_hub()
    followed = []

    async def connect(sessions: Any, _after: Any, **_more: Any) -> Any:
        followed.append(list(sessions))
        return Listener()

    monkeypatch.setattr(host.outside, "looked_at", looked_at)
    monkeypatch.setattr(hub, "connect", connect)
    monkeypatch.setattr(hub, "disconnect", lambda _listener: None)
    for note in (
        Note("outside", {"session": session}), Note("ask", {"session": session, "ask": "secret"}),
        Note("sessions", {"sessions": [{"id": session, "outside": True, "said": "secret"}]}),
        Note("sessions", {"sessions": [{"id": session, "outside": True, "said": "secret"}, {"id": mine.id, "outside": False}]}),
        Note("ask", {"session": mine.id, "ask": "plain"}),
    ):
        notes.put_nowait(note)
    route = next(each for each in build_console_router(lambda: _given(host), lambda: "").routes if each.path.endswith("/stream"))

    class Request:
        headers: dict[str, str] = {}

        async def is_disconnected(self) -> bool:
            return notes.empty() and len(said_there) > 2

    said_there: list[str] = []
    answer = await route.endpoint(Request(), session=[session, mine.id], after=None)
    async for piece in answer.body_iterator:
        said_there.append(piece)
        if "plain" in piece:
            break
    assert (looked, followed) == ([[mine.id]], [[mine.id]])
    assert "secret" not in "".join(said_there) and session not in "".join(said_there) and mine.id in "".join(said_there)


async def _given(host: Any) -> Any:
    return host


def test_the_later_of_two_turns_is_told_by_their_rows_where_one_does_not_say_when_it_ended():
    failed, after = {"ended_at": 100.0, "rev": 5}, {"ended_at": 0.0, "rev": 9}
    assert _later(after, failed) and not _later(failed, after)
    assert _later({"ended_at": 200.0, "rev": 5}, {"ended_at": 100.0, "rev": 9})


async def test_one_that_the_user_linked_elsewhere_is_left_so_by_the_next_list(there, tmp_path):  # noqa: F811
    host, _driver, homes = await _two_accounts(there, tmp_path)
    await host.outside.share("fake", True)
    other = tmp_path / "other"
    other.mkdir()
    sharing._unlink(homes[0] / "projects")
    sharing._link(other, homes[0] / "projects")
    await listed(host)
    assert (homes[0] / "projects").resolve() == other.resolve() and sharing.is_link(homes[1] / "projects")
    # Asked to, it is the user's word.
    await host.outside.share("fake", True)
    assert (homes[0] / "projects").resolve() == (tmp_path / "own-home" / "projects").resolve()


async def test_nothing_of_one_gone_on_with_is_told_to_a_page_on_another_computer_by_any_route(there, tmp_path, monkeypatch):  # noqa: F811
    """Whatever route there is, also one that is made later: no word of it, and not that it is there."""
    host, client, _driver, _theirs, session = await gone_on(there, tmp_path)
    theirs = await over(host, await say(client, session, "!say plum"))
    await settled(host)
    asks, _ = await host.ledger.create(
        lanlan_name="Lan", route="task_agent", source="console", title="plum asks", user_text="plum", dispatch_text="plum", session_id=session,
    )
    await host.ledger.transition(asks.id, "working")
    await host.ledger.transition(asks.id, "waiting_user", pending_question='{"kind": "report", "id": "q", "question": "which plum?"}')
    other = await host.ledger.create_session(name="Mole", lanlan_name="Lan", kind="single")
    plain, _ = await host.ledger.create(
        lanlan_name="Lan", route="task_agent", source="console", title="pear", user_text="pear", dispatch_text="pear", session_id=other.id,
    )
    routes = [
        route.path for route in build_console_router(lambda: _given(host), lambda: "").routes
        # (The stream does not end. ``/outside`` is not passed on by the plugin server at all.)
        if "GET" in route.methods and route.path != "/console/stream" and not route.path.startswith("/console/outside")
    ]
    given = {"name": "fake", "entry_id": "x", "artifact_id": "x"}

    async def telling(words: tuple[str, ...], of: tuple[Any, str]) -> set[str]:
        found = set()
        for path in routes:
            url = path.format(**given, session_id=of[1], commission_id=of[0].id)
            answer = await client.get(url, headers=HEADERS, params={"commission": of[0].id, "seq": 1, "field": "text", "q": words[0]})
            assert answer.status_code in (200, 400, 404, 409, 501), (path, answer.text)
            if answer.status_code == 200 and any(word in answer.text for word in words):
                found.add(path)
        return found

    # (Its own rows, too: what is asked in a session for no commission.)
    # Most was used for the one that has nothing to do with it: what most was used for is told of by its name.
    for of, much in ((theirs.id, 900), (f"session:{session}", 900), (plain.id, 9000)):
        await host.ledger.append_event(of, "usage", {"input": much, "cache_read": 0, "cache_write": 0, "output": 100})
    # Where a page begins to read what happened, it is told how all of them stood there.
    monkeypatch.setattr(nekopower_settings, "CONSOLE_TIMELINE_RECENT_EVENT_ROWS", 0)
    words = ("plum", "Fix the shop", session, theirs.id, asks.id)
    before = await telling(words, (theirs, session))
    for path in ("commissions", "commissions/{commission_id}", "commissions/{commission_id}/events", "timeline", "waits", "board", "sessions", "questions", "timeline/start", "runtimes/{name}/accounts",
                 "usage", "usage/requests", "journal/search"):
        assert f"/console/{path}" in before
    about_other = await telling(("pear", other.id), (plain, other.id))
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: True)
    assert await telling(words, (theirs, session)) == set()
    # And all the rest is told as before.
    assert await telling(("pear", other.id), (plain, other.id)) == about_other
    # Nor where it was put away.
    await host.ledger.transition(asks.id, "cancelled")
    await host.ledger.run(lambda conn: conn.execute("UPDATE agents SET dismissed_at = 1 WHERE session_id = ?", (session,)))
    assert await telling(words, (theirs, session)) == set()
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: False)
    assert "/console/library" in await telling(words, (theirs, session))


async def test_one_that_is_linked_is_not_parted_while_somebody_signs_in_as_it_in_their_own_terminal(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, homes = await _two_accounts(there, tmp_path)
    await host.outside.share("fake", True)
    book, signing_in = driver.accounts, []
    real = book.account

    async def account(runtime: str, account_id: str) -> Any:
        found = await real(runtime, account_id)
        return replace(found, state="signing_in") if account_id in signing_in else found

    monkeypatch.setattr(book, "account", account)
    signing_in.extend(each.id for each in await book.accounts("fake") if each.id != "own")
    with pytest.raises(OutsideRefused) as refused:
        await host.outside.share("fake", False)
    assert refused.value.code == "in_use" and all(sharing.is_link(home / "projects") for home in homes)
    signing_in.clear()
    await host.outside.share("fake", False)
    assert not any(sharing.is_link(home / "projects") for home in homes)


async def test_those_of_other_programs_take_nobodys_place_on_a_page_on_another_computer(there, tmp_path, monkeypatch):  # noqa: F811
    """A list that is cut off somewhere has as many of the host's own as there would be without them."""
    host, client, _driver, _theirs, session = await gone_on(there, tmp_path)
    mine = await host.ledger.create_session(name="Mole", lanlan_name="Lan", kind="single")
    for whose in (mine.id, session, session, session):
        done, _ = await host.ledger.create(
            lanlan_name="Lan", route="task_agent", source="console", title="pear", dispatch_text="pear", session_id=whose,
        )
        await host.ledger.transition(done.id, "cancelled")
    # The other is the one used last.
    await host.ledger.run(lambda conn: (
        conn.execute("UPDATE commissions SET updated_at = updated_at + 5, created_at = created_at + 5 WHERE session_id = ?", (session,)),
        conn.execute("UPDATE sessions SET last_active_at = last_active_at + 5 WHERE id = ?", (session,)),
    ))
    monkeypatch.setattr(nekopower_settings, "BOARD_LOOSE_MAX", 1)

    async def listed_here() -> tuple[Any, ...]:
        board = (await client.get("/console/board", headers=HEADERS)).json()
        commissions = (await client.get("/console/commissions?limit=1", headers=HEADERS)).json()
        return [card["id"] for card in board["loose"]], [row["session_id"] for row in commissions["commissions"]], commissions["more"]

    assert await listed_here() == ([session], [session], True)
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: True)
    assert await listed_here() == ([mine.id], [mine.id], False)
    await host.ledger.run(lambda conn: (
        conn.execute("UPDATE agents SET dismissed_at = 1 WHERE session_id = ?", (mine.id,)),
        conn.execute("UPDATE agents SET dismissed_at = 2 WHERE session_id = ?", (session,)),
    ))
    library = (await client.get("/console/library?limit=1", headers=HEADERS)).json()
    assert ([row["session_id"] for row in library["familiars"]], library["total"]) == ([mine.id], 1)
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: False)
    library = (await client.get("/console/library?limit=1", headers=HEADERS)).json()
    assert ([row["session_id"] for row in library["familiars"]], library["total"]) == ([session], 2)


async def test_what_could_not_be_done_for_want_of_room_is_not_done_later_unasked(there, tmp_path, monkeypatch):  # noqa: F811
    from utils import file_utils

    host, _driver, homes = await _two_accounts(there, tmp_path)
    real, written = file_utils.atomic_write_json, []

    def full(path: Any, value: Any, *more: Any, **named: Any) -> None:
        if Path(path).name == "outside-shared.json":
            if written:
                raise OSError(28, "No space left on device")
            written.append(value)
        real(path, value, *more, **named)

    def no_room(*_what: Any) -> Any:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as now:
        now.setattr(file_utils, "atomic_write_json", full)
        now.setattr(sharing, "share", no_room)
        with pytest.raises(OutsideRefused) as refused:
            await host.outside.share("fake", True)
    assert refused.value.code == "failed" and written == [["fake"]]
    # There is room again.
    await listed(host)
    assert not any(sharing.is_link(home / "projects") for home in homes)


async def test_one_that_is_kept_beside_does_not_make_the_shared_one_look_later_than_it_is(there):  # noqa: F811
    """An account had another one of the same id, used later; by that time the shared one would be among the latest."""
    host, _client, _driver, theirs = there
    theirs.put("one", "a")
    records, now = host.outside.records, host.ledger._clock()
    old, late = (replace(theirs.rows["one"], updated_at=now - days * 86400.0) for days in (40, 1))
    for account, row in (("own", old), ("acc", late)):
        await records.put("fake", account, [row], whole=False, since=None, archived=True, projects={})
    held = (await records.listing(since=None))["sessions"][0]
    await records.settle_accounts("fake", there=frozenset({"own", "acc"}), linked=frozenset({"acc"}), own="own")
    # All of the last thirty days, and it is not among them.
    await records.put("fake", "own", [], whole=True, since=now - 30 * 86400.0, archived=True, projects={})
    assert (await records.get(held.id)).missing_since is None
    # All there are: now it is known.
    await records.put("fake", "own", [], whole=True, since=None, archived=True, projects={})
    assert (await records.get(held.id)).missing_since is not None


async def test_one_that_is_another_accounts_now_is_soon_called_what_it_is_called_there(there, tmp_path, monkeypatch):  # noqa: F811
    host, driver, _homes = await _two_accounts(there, tmp_path)
    theirs = there[3]
    first, second = [account.id for account in await driver.accounts.accounts("fake") if account.id != "own"]
    theirs.put("one", "a")
    has = {first: "Called this", second: "Called that"}

    async def listing(place: Any, **_more: Any) -> Listing:
        title = has.get(place.account)
        if place.account == first:
            # The other one tells of its own before.
            await asyncio.sleep(0.05)
        return Listing((replace(theirs.rows["one"], title=title, archived=place.account == second),) if title else ())

    monkeypatch.setattr(theirs, "list", listing)
    await host.outside.records.put("fake", first, [replace(theirs.rows["one"], title="Called this")], whole=False, since=None, archived=True, projects={})
    await listed(host)
    held = await _old_one(host)
    assert (held.found_as, held.title, held.archived) == (first, "Called this", False)
    # It is deleted there, and is in the other account still.
    del has[first]
    await listed(host)
    assert (await _old_one(host)).found_as == second
    # Whoever looks at the list next has it as it is there, and need not wait until it is time to ask again.
    await host.outside.listing(days=30, archived=True)
    await wait_until(lambda: host.outside._refreshing.done(), what="the places being asked once more")
    (held,) = (await host.outside.records.listing(archived=True))["sessions"]
    assert (held.found_as, held.title, held.archived) == (second, "Called that", True)
    # And that is that.
    assert host.outside._asked_at is not None


async def test_an_account_says_who_works_with_it_however_many_of_the_users_own_do(there, tmp_path, monkeypatch):  # noqa: F811
    """To a page on another computer: those are not told of, and take nobody's place."""
    host, _client, _driver, _theirs, session = await gone_on(there, tmp_path)
    mine = await host.ledger.create_session(name="Mole", lanlan_name="Lan", kind="single", wanted_runtime="fake")
    await host.ledger.run(lambda conn: (
        conn.execute("UPDATE sessions SET runtime = 'fake', account = 'own', last_active_at = last_active_at - 60 WHERE id = ?", (mine.id,)),
    ))
    monkeypatch.setattr("nekopower.host.familiar_accounts._LOOKED_AT", 1)

    async def users(outside: bool) -> list[str]:
        (own,) = [each for each in (await host.accounts.listing("fake", outside=outside))["accounts"] if each["id"] == "own"]
        return [each["session_id"] for each in own["used_by"]]

    assert (await users(True), await users(False)) == ([session], [mine.id])
