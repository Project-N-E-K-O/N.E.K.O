"""Sessions that work with the accounts registered for a kind of agent (design document ``07``).

A process for each account, what is asked of one before a session is opened
in it, and what is said of an account that cannot be worked with. Against
the fake agent of ``fake_acp.py``, with a real book of accounts.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nekopower.acp.account_book import AccountBook
from nekopower.acp.accounts import AccountRefused, AccountWays, KeyField
from nekopower.acp.catalog import Detect, Found, Kind
from nekopower.acp.driver import NOTE_FILE, AcpLaunch, AcpRuntime
from tests.unit.nekopower.fakes import Recorder
from tests.unit.nekopower.test_acp_driver import FAKE, make_spec

pytestmark = pytest.mark.integration_serial

KIND = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none")
WAYS = AccountWays(
    home={"FAKE_ACP_ACCOUNT": ""}, sign_in=("login",), key_fields=(KeyField("key", "FAKE_ACP_SEEN_KEY"),),
    overrides=("FAKE_ACP_SEEN_KEY",), quota="after_session",
)
SOMEBODY = {"state": "authenticated", "accounts": [{"email": "a@example.com"}]}


class Desk:
    """A driver of the fake agent with a book of accounts for it."""

    def __init__(self, tmp_path: Path, kind: Kind = KIND, **environment: str) -> None:
        self.home = tmp_path / "agent-home"
        self.events = Recorder()
        everything = {
            **os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "FAKE_ACP_HOME": str(self.home), "FAKE_ACP_SEEN_KEY": "the user's own", **environment,
        }
        self.root = tmp_path / "accounts"
        self.book = AccountBook(
            self.root, find=lambda _name: Found(command=(sys.executable, str(FAKE)), path=str(FAKE)),
            kinds={kind.id: kind}, ways={kind.id: WAYS}.get, environment=lambda: everything,
            window=lambda *_args: None,
        )
        self.runtime = AcpRuntime(
            self.events, None, name=kind.display, kind=kind, accounts=self.book, environment=everything,
            launch=lambda: AcpLaunch(argv=(sys.executable, str(FAKE)), env={}),
        )

    def record(self, kind: str) -> list[dict[str, Any]]:
        try:
            lines = (self.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [row for row in map(json.loads, lines) if row["kind"] == kind]

    async def with_key(self, key: str) -> str:
        return (await self.book.add_key(KIND.id, {"key": key})).id

    async def started(self, spec: Any) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.start(spec)
        return await self.events.wait_for(
            lambda event: event["type"] in ("started", "error") and event["session_id"] == spec.session_id, start=position
        )

    async def run(self, session_id: str, text: str) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.prompt(session_id, text)
        return await self.events.wait_ended(session_id, 20.0, start=position)

    async def state_of(self, account_id: str) -> str:
        return (await self.book.account(KIND.id, account_id)).state


@pytest.fixture
async def desk(tmp_path: Path):
    made: list[Desk] = []

    def make(kind: Kind = KIND, **environment: str) -> Desk:
        made.append(Desk(tmp_path, kind, **environment))
        return made[-1]

    yield make
    for item in made:
        await item.runtime.shutdown()
        await item.book.close()


async def test_two_accounts_work_side_by_side_each_in_a_process_of_its_own(desk, tmp_path: Path) -> None:
    at = desk()
    one, other = await at.with_key("key-one"), await at.with_key("key-other")
    # Nothing is started ahead: which account the first session works with is not known.
    await at.runtime.prepare(None)
    assert at.record("initialize") == []

    specs = {
        name: make_spec(tmp_path, name, account=account)
        for name, account in (("s1", one), ("s2", other), ("s3", one), ("s4", "own"))
    }
    started = await asyncio.gather(*(at.started(spec) for spec in specs.values()))
    assert [event["type"] for event in started] == ["started"] * 4
    ended = await asyncio.gather(*(at.run(name, "!say done") for name in specs))
    assert [event["reason"] for event in ended] == ["completed"] * 4
    # Two sessions of one account share a process; each account has its key, and the user's own is as it was.
    assert sorted(row["env"]["FAKE_ACP_SEEN_KEY"] for row in at.record("initialize")) == ["key-one", "key-other", "the user's own"]
    # It is noted with the session, so that what the agent calls it can be traced to who worked in it.
    noted = {name: json.loads(Path(spec.session_dir, NOTE_FILE).read_text(encoding="utf-8")).get("account") for name, spec in specs.items()}
    assert noted == {"s1": one, "s2": other, "s3": one, "s4": "own"}


async def test_the_account_used_last_is_the_one_used_where_none_is_named(desk, tmp_path: Path) -> None:
    at = desk()
    one = await at.with_key("key-one")
    assert await at.book.default(KIND.id) == "own"
    await at.started(make_spec(tmp_path, account=one))
    assert await at.book.default(KIND.id) == one


async def test_an_account_that_was_removed_or_is_being_signed_in_to_starts_no_process(desk, tmp_path: Path) -> None:
    at = desk()
    gone = await at.with_key("key-one")
    await at.book.remove(KIND.id, gone)
    refused = await at.started(make_spec(tmp_path, account=gone))
    assert (refused["type"], refused["command"], refused["code"]) == ("error", "start", "account_gone")
    assert refused["params"] == {"account": gone}

    begun = await at.book.add_subscription(KIND.id, understood=True)
    waiting = await at.started(make_spec(tmp_path, "s2", account=begun.account.id))
    assert (waiting["type"], waiting["code"]) == ("error", "account_needs_login")
    assert at.record("initialize") == []


async def test_an_agent_that_opens_a_session_without_a_sign_in_is_asked_first(desk, tmp_path: Path) -> None:
    at = desk(dataclasses.replace(KIND, opens_unsigned=True), FAKE_ACP_ACCOUNT=str(tmp_path / "own"))
    (tmp_path / "own").mkdir()
    refused = await at.started(make_spec(tmp_path))
    assert (refused["type"], refused["code"], refused["params"]) == ("error", "account_needs_login", {"account": "own"})
    assert at.record("session/new") == [] and await at.state_of("own") == "needs_login"

    # Signed in since, it is started again: the process that said so is not asked a second time.
    (tmp_path / "own" / "who.json").write_text(json.dumps(SOMEBODY), encoding="utf-8")
    assert (await at.started(make_spec(tmp_path)))["type"] == "started"
    assert len(at.record("initialize")) == 2 and await at.state_of("own") != "needs_login"


async def test_an_agent_that_does_not_know_the_question_is_not_held_up_by_it(desk, tmp_path: Path) -> None:
    at = desk(dataclasses.replace(KIND, opens_unsigned=True))
    assert (await at.started(make_spec(tmp_path)))["type"] == "started"


async def test_a_session_nobody_is_signed_in_for_says_so_by_its_code(desk, tmp_path: Path) -> None:
    at = desk(FAKE_ACP_AUTH="required")
    refused = await at.started(make_spec(tmp_path))
    assert (refused["type"], refused["code"], refused["params"]) == ("error", "account_needs_login", {"account": "own"})
    assert await at.state_of("own") == "needs_login"


@pytest.mark.parametrize(("error", "code", "more"), [
    ({"code": -32000, "message": "Authentication required"}, "account_needs_login", {}),
    ({"code": -32003, "message": "over"}, "account_quota", {"resets_at": None}),
    ({"code": -32003, "message": "over", "data": {"resetsAt": "2027-01-15T08:00:00Z"}}, "account_quota", {"resets_at": 1800000000.0}),
    ({"code": -32603, "message": "something else"}, None, None),
])
async def test_a_turn_that_ends_over_its_account_says_which_and_why(desk, tmp_path: Path, error, code, more) -> None:
    at = desk()
    account = await at.with_key("key-one")
    await at.started(make_spec(tmp_path, account=account))
    ended = await at.run("s1", "!error " + json.dumps(error))
    assert (ended["reason"], ended.get("code")) == ("error", code)
    if code is None:
        assert "params" not in ended and await at.state_of(account) != "needs_login"
        return
    assert ended["params"] == {"account": account, **more}
    assert (await at.state_of(account) == "needs_login") is (code == "account_needs_login")


async def test_an_agent_that_asks_for_a_sign_in_offline_too_is_not_taken_at_its_word(desk, tmp_path: Path) -> None:
    """OpenCode does: nobody can tell from it whether the account is at fault, or the network."""
    at = desk(dataclasses.replace(KIND, asks_sign_in_offline=True))
    account = await at.with_key("key-one")
    await at.started(make_spec(tmp_path, account=account))
    ended = await at.run("s1", "!error " + json.dumps({"code": -32000, "message": "Authentication required"}))
    assert (ended["reason"], ended["code"], ended["params"]) == ("error", "account_or_network", {"account": account})
    assert "network" in ended["error"] and "Authentication required" in ended["error"]
    assert await at.state_of(account) != "needs_login"
    # It found out as it came up: what comes next is put to one that comes up anew.
    position = len(at.events.events)
    await at.runtime.close("s1")
    await at.events.wait_ended("s1", 20.0, start=position)
    await at.started(make_spec(tmp_path, "s2", account=account))
    assert len(at.record("initialize")) == 2


async def test_a_start_refused_so_says_both_as_well(desk, tmp_path: Path) -> None:
    at = desk(dataclasses.replace(KIND, asks_sign_in_offline=True), FAKE_ACP_AUTH="required")
    refused = await at.started(make_spec(tmp_path))
    assert (refused["type"], refused["code"], refused["params"]) == ("error", "account_or_network", {"account": "own"})
    assert "network" in refused["message"] and await at.state_of("own") != "needs_login"


async def test_what_an_agent_tells_of_its_quota_is_kept_with_the_account_its_process_works_with(desk, tmp_path: Path) -> None:
    at = desk()
    one, other = await at.with_key("key-one"), await at.with_key("key-other")
    await asyncio.gather(at.started(make_spec(tmp_path, "s1", account=one)), at.started(make_spec(tmp_path, "s2", account=other)))
    told = {"pools": [{"poolId": "weekly", "state": "exhausted", "meters": []}]}
    await at.run("s1", "!quota " + json.dumps(told))
    async with asyncio.timeout(10):
        while (await at.book.account(KIND.id, one)).quota is None:
            await asyncio.sleep(0.01)
    (pool,) = (await at.book.account(KIND.id, one)).quota["pools"]
    assert (pool["id"], pool["state"]) == ("weekly", "exhausted")
    assert (await at.book.account(KIND.id, other)).quota is None


async def test_an_account_is_not_changed_while_a_process_is_on_its_way_up_with_what_it_was(desk, tmp_path: Path, monkeypatch) -> None:
    """Whoever wanted that session may have stopped its commission: nothing on record says it is in use then."""
    at = desk()
    one, other = await at.with_key("key-one"), await at.with_key("key-other")

    async def nobody(_runtime: str, _account: str) -> list[dict[str, Any]]:
        return []

    at.book.bind(working=nobody, let_go=lambda _runtime, account: at.runtime.let_go_of(account))
    environment, given, go = at.book.environment, asyncio.Event(), asyncio.Event()

    async def slow(runtime: str, account: str) -> dict[str, str]:
        found = await environment(runtime, account)
        given.set()
        await go.wait()
        return found

    monkeypatch.setattr(at.book, "environment", slow)
    starting = asyncio.create_task(at.started(make_spec(tmp_path, "s1", account=one)))
    await given.wait()
    for change in (lambda: at.book.change_key(KIND.id, one, {"key": "key-new"}), lambda: at.book.remove(KIND.id, one)):
        with pytest.raises(AccountRefused) as refused:
            await change()
        assert refused.value.code == "account_in_use"
    # Another account is none of its.
    await at.book.change_key(KIND.id, other, {"key": "key-new"})
    go.set()
    started = await starting
    assert started["type"] == "started"
    # Up, and idle, it is ended for the change: what comes after works with the new key.
    await at.book.change_key(KIND.id, one, {"key": "key-new"})
    await at.started(make_spec(tmp_path, "s2", account=one))
    assert [row["env"]["FAKE_ACP_SEEN_KEY"] for row in at.record("initialize")] == ["key-one", "key-new"]


async def _at_work(at: Desk, session_id: str, tmp_path: Path) -> tuple["asyncio.Task[dict[str, Any]]", Path]:
    """Begin a turn; return it at work, with the file that is to be there for it to end."""
    over = tmp_path / "over"
    turn = asyncio.create_task(at.run(session_id, f"!until {over}"))
    async with asyncio.timeout(20):
        while not at.runtime._sessions[session_id].busy:
            await asyncio.sleep(0.01)
    return turn, over


async def test_a_process_that_was_replaced_and_still_has_a_session_is_one_of_its_account(desk, tmp_path: Path) -> None:
    """It holds a session it was not let go of, so the next one gets a new process; those in it stay there."""
    at = desk(FAKE_ACP_CLOSE_FAILS="1")
    one = await at.with_key("key-one")
    for name in ("s1", "s2"):
        await at.started(make_spec(tmp_path, name, account=one))
    before = at.runtime._sessions["s1"].process
    await at.runtime.close("s2")
    async with asyncio.timeout(20):
        while not before.unreleased:
            await asyncio.sleep(0.01)
    await at.started(make_spec(tmp_path, "s3", account=one))
    after = at.runtime._sessions["s3"].process
    assert after is not before and before.connection.alive and before not in at.runtime._processes.values()
    turn, over = await _at_work(at, "s1", tmp_path)
    assert await at.runtime.let_go_of(one) is False and before.connection.alive and after.connection.alive
    over.touch()
    assert (await turn)["reason"] == "completed"
    # Idle, it goes with the other: its session would go on with the key as it was.
    assert await at.runtime.let_go_of(one) is True
    assert not before.connection.alive and not after.connection.alive


async def test_all_the_processes_of_an_account_end_though_whoever_wanted_it_goes_away(desk, tmp_path: Path, monkeypatch) -> None:
    at = desk()
    await at.started(make_spec(tmp_path, "s1", account="own"))
    (key, process), = at.runtime._processes.items()
    # Another of the same account beside it, as where a session has a process of its own.
    beside = SimpleNamespace(key=key, sessions={}, retiring=False)
    monkeypatch.setitem(at.runtime._processes, "beside", beside)
    ended, retire = [], at.runtime._retire

    async def slow(item: Any) -> None:
        await asyncio.sleep(0.05)
        if item is not beside:
            await retire(item)
        ended.append(item)

    monkeypatch.setattr(at.runtime, "_retire", slow)
    letting = asyncio.create_task(at.runtime.let_go_of("own"))
    await asyncio.sleep(0.01)
    letting.cancel()
    del at.runtime._processes["beside"]
    async with asyncio.timeout(20):
        while len(ended) < 2:
            await asyncio.sleep(0.01)
    assert not process.connection.alive and beside.retiring


async def test_the_processes_of_an_account_are_let_go_of_and_those_of_the_others_stay(desk, tmp_path: Path) -> None:
    at = desk()
    one, other = await at.with_key("key-one"), await at.with_key("key-other")
    await asyncio.gather(at.started(make_spec(tmp_path, "s1", account=one)), at.started(make_spec(tmp_path, "s2", account=other)))
    processes = {at.runtime._account_in(key): process for key, process in at.runtime._processes.items()}
    # Not while a session is at work in one.
    turn, over = await _at_work(at, "s1", tmp_path)
    assert await at.runtime.let_go_of(one) is False and processes[one].connection.alive
    over.touch()
    assert (await turn)["reason"] == "completed"
    assert await at.runtime.let_go_of(one) is True
    # Gone when it returns: the directory of the account can be removed then.
    assert not processes[one].connection.alive and processes[other].connection.alive
    assert (await at.run("s2", "!say still here"))["reason"] == "completed"
    # Taken up again, the session goes on with its account in a new process.
    again = await at.started(make_spec(tmp_path, "s1", account=one))
    assert again["type"] == "started" and again["resumed"] is True
    assert [row["env"]["FAKE_ACP_SEEN_KEY"] for row in at.record("initialize")].count("key-one") == 2


async def test_when_a_quota_is_back_is_asked_where_the_refusal_does_not_say(desk, tmp_path: Path) -> None:
    """Codex refuses the turn with no time to it, and says it when it is asked what is left."""
    at = desk()
    account = await at.with_key("key-one")
    meter = {"meterId": "primary", "usedPercent": 100, "status": "exceeded"}
    left = {"pools": [
        {"poolId": "plan", "state": "exhausted", "meters": [
            {**meter, "resetsAt": "2027-01-15T07:00:00Z"}, {**meter, "meterId": "week", "resetsAt": "2027-01-15T08:00:00Z"},
            {"meterId": "other", "usedPercent": 3, "status": "ok", "resetsAt": "2027-02-01T08:00:00Z"},
        ]},
        {"poolId": "credits", "state": "exhausted", "meters": [{"meterId": "balance", "status": "exceeded"}]},
    ]}
    await at.started(make_spec(tmp_path, account=account))
    (at.root / account / "quota.json").write_text(json.dumps(left), encoding="utf-8")
    ended = await at.run("s1", "!error " + json.dumps({"code": -32003, "message": "over", "data": {"poolId": "credits"}}))
    # Once the last of what is used up is back: not when something else begins anew.
    assert ended["params"] == {"account": account, "resets_at": 1800000000.0}
    assert [pool["id"] for pool in (await at.book.account(KIND.id, account)).quota["pools"]] == ["plan", "credits"]
