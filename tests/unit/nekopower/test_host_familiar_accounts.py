"""What the host and its console do with the accounts of its runtimes (design document ``07``), against the fake agent.

The accounts themselves are in ``test_acp_account_book.py``, the processes
of each in ``test_acp_account_sessions.py``. Here: which one a session works
with and keeps to, what becomes of a commission that is stuck on one, and
what the pages are told and may ask.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings
from nekopower import runtime_drivers
from nekopower.acp.accounts import AccountWays, KeyField
from nekopower.host import familiar_accounts
from nekopower.acp.catalog import Detect, Kind
from tests.unit.nekopower.fake_kinds import FakeKind
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    scripted_runtime,
    wait_status,
    wait_until,
)

pytestmark = pytest.mark.integration_serial

TOKEN = "a-token"
HEADERS = {TOKEN_HEADER: TOKEN}
KIND = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none", min_version="2.0.0")
WAYS = AccountWays(
    home={"FAKE_ACP_ACCOUNT": ""}, sign_in=("login",), sign_in_then="/login",
    key_fields=(KeyField("key", "FAKE_ACP_SEEN_KEY"), KeyField("base_url", "FAKE_URL", required=False)),
    overrides=("FAKE_ACP_SEEN_KEY",), quota="after_session",
)


@pytest.fixture
async def at(tmp_path: Path, monkeypatch) -> Any:
    """``(host, client, driver)``: a host with the fake kind beside its own runtimes, and its console."""
    driver = FakeKind(KIND, tmp_path, ways=WAYS)
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), driver))
    done = [call("report", {"status": "ready", "summary": "built in"}, "call-r"), finish("tool_calls")]
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: ScriptedLLM([list(done) for _ in range(4)])),
        task_agent_model=fake_model, decision_llm=FakeDecisionLLM(),
    )

    async def get_host() -> Any:
        return host

    async def character() -> str | None:
        return "Lan"

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, character=character))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers=HEADERS,
    ) as client:
        yield host, client, driver
    await let_go(host)
    await host.shutdown()


async def _json(answer: Any, status: int = 200) -> dict[str, Any]:
    got = await answer
    assert got.status_code == status, got.text
    body = got.json()
    return body if status == 200 else body["detail"]


async def _with_key(client: Any, key: str, **more: Any) -> str:
    return (await _json(client.post("/console/runtimes/fake/accounts", json={"login": "key", "key": key, **more})))["account"]["id"]


async def _familiar(client: Any, name: str, **more: Any) -> str:
    made = await _json(client.post("/console/familiars", json={"name": name, "runtime": "fake", **more}))
    return made["session_id"]


async def _begun(host: Any, session_id: str) -> str:
    """Hand a session a commission once it has nothing in hand; returns its id."""
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    return await host.commission_in_session(session_id, "tidy up")


async def _worked(host: Any, session_id: str, status: str = "done") -> Any:
    return await wait_status(host, await _begun(host, session_id), status, timeout=30)


async def _row(client: Any, session_id: str) -> dict[str, Any]:
    sessions = (await _json(client.get("/console/sessions")))["sessions"]
    (row,) = [item for item in sessions if item["id"] == session_id]
    return row


# ---------------------------------------------------------------------------
# Which account a session works with
# ---------------------------------------------------------------------------


async def test_a_familiar_works_with_the_account_it_was_made_for_and_the_next_one_with_the_last_used(at) -> None:
    host, client, driver = at
    one = await _with_key(client, "key-one", name="work")
    chosen = await _familiar(client, "Shop site", account=one)
    unsaid = await _familiar(client, "Garden")
    assert (await _row(client, chosen))["account"] == {"id": one, "name": "work", "key": True}
    # Nobody named one, and it has not begun: which it will be is not known.
    assert (await _row(client, unsaid))["account"] is None

    assert (await _worked(host, chosen)).runtime == "fake"
    await _worked(host, unsaid)
    # The one used last, the first time it began; and it is kept.
    assert (await host.ledger.get_session(unsaid)).account == one
    assert {row["env"].get("FAKE_ACP_SEEN_KEY") for row in driver.sessions()} == {"key-one"}

    # Another used since: each stays with its own.
    other = await _with_key(client, "key-other")
    third = await _familiar(client, "Kitchen", account=other)
    await _worked(host, third)
    assert (await _json(client.get("/console/runtimes/fake/accounts")))["default"] == other
    await _worked(host, unsaid)
    assert (await host.ledger.get_session(unsaid)).account == one
    assert (await host.ledger.get_session(third)).account == other


async def test_a_session_begun_before_accounts_were_kept_stays_with_the_users_own_sign_in(at) -> None:
    host, client, driver = at
    session_id = await _familiar(client, "Shop site")
    await _worked(host, session_id)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    await host.ledger.update_session(session_id, account="")
    # Another account is the one used last by now.
    other = await _with_key(client, "key-other")
    await _worked(host, await _familiar(client, "Garden", account=other))
    await _worked(host, session_id)
    assert (await host.ledger.get_session(session_id)).account == "own"
    # What is left of it is told once its agent said something of it.
    assert await host.accounts.left("fake", "own") is None and await host.accounts.left("fake", "nobody") is None
    assert await host.accounts.left("builtin", "own") is None
    await host.accounts.of("fake").note_quota("fake", "own", {"pools": [{"poolId": "p", "state": "available"}]})
    left = await host.accounts.left("fake", "own")
    assert left["id"] == "own" and [pool["id"] for pool in left["quota"]["pools"]] == ["p"]
    # A page has it with how the session stands.
    assert (await _json(client.get(f"/console/sessions/{session_id}/meter")))["allowance"] == {"commission": None, "own": left, "daily": None}


async def test_a_member_is_made_in_a_runtime_and_with_an_account_as_the_user_says(at) -> None:
    host, client, _driver = at
    one = await _with_key(client, "key-one")
    await _json(client.post("/console/familiars", json={"name": "Shop site", "preset": "general"}))
    made = await _json(client.post("/console/familiars/member", json={"project": "Shop site", "runtime": "fake", "account": one}))
    kept = await host.ledger.get_session(made["session_id"])
    assert (kept.wanted_runtime, kept.account) == ("fake", one)
    for body, code, status in (
        ({"runtime": "nowhere"}, "runtime_unknown", 400), ({"runtime": "fake", "account": "x"}, "no_account", 404),
        ({"account": one}, "no_account", 404),
    ):
        refused = await _json(client.post("/console/familiars/member", json={"project": "Shop site", **body}), status)
        assert refused["code"] == code


async def test_a_familiar_is_not_made_with_an_account_there_is_none_of(at) -> None:
    host, client, _driver = at
    for body in ({"runtime": "fake", "account": "x"}, {"account": "own"}):
        refused = await _json(client.post("/console/familiars", json={"name": "Shop site", **body}), 404)
        assert refused["code"] == "no_account"
    # Nothing was made of it.
    assert await host.space.get_project("Shop site") is None


# ---------------------------------------------------------------------------
# Stuck on an account
# ---------------------------------------------------------------------------


async def test_a_session_whose_account_was_removed_is_stuck_and_says_so_and_goes_nowhere_else(at) -> None:
    host, client, _driver = at
    one = await _with_key(client, "key-one")
    session_id = await _familiar(client, "Shop site", account=one)
    await _worked(host, session_id)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    left = await _json(client.delete(f"/console/runtimes/fake/accounts/{one}"))
    assert [item["id"] for item in left["accounts"]] == ["own"] and left["default"] == "own"
    assert (await _row(client, session_id))["account"] == {"id": one, "name": "", "gone": True}

    commission = await _worked(host, session_id, "blocked")
    stuck = await host.task_agents.stuck_on_runtime(commission)
    assert (stuck["wanted"], stuck["code"], stuck["account"]) == ("fake", "account_gone", {"id": one, "name": ""})
    # What is on record was said there: the built-in runtime does not take it over, and is not offered to.
    assert (await host.ledger.get_session(session_id)).runtime == "fake"
    assert stuck["builtin"] is False and await host.task_agents.give_to_builtin(commission.id) is False


async def test_one_that_never_began_with_the_account_that_was_removed_may_be_taken_over(at) -> None:
    host, client, _driver = at
    one = await _with_key(client, "key-one")
    session_id = await _familiar(client, "Shop site", account=one)
    await _json(client.delete(f"/console/runtimes/fake/accounts/{one}"))
    commission = await _worked(host, session_id, "blocked")
    stuck = await host.task_agents.stuck_on_runtime(commission)
    assert (stuck["code"], stuck["builtin"]) == ("account_gone", True)
    assert await host.task_agents.give_to_builtin(commission.id) is True
    assert (await wait_status(host, commission.id, "done", timeout=30)).runtime == "builtin"


async def test_a_commission_that_runs_out_of_quota_is_stuck_till_the_user_sees_to_it(at) -> None:
    host, client, driver = at
    one = await _with_key(client, "key-one", name="work")
    session_id = await _familiar(client, "Shop site", account=one)
    driver.environment["FAKE_ACP_STEPS"] = json.dumps([
        "say looking", "error " + json.dumps({"code": -32003, "message": "over", "data": {"resetsAt": "2027-01-15T08:00:00Z"}}),
    ])
    commission = await _worked(host, session_id, "blocked")
    stuck = await host.task_agents.stuck_on_runtime(commission)
    assert (stuck["code"], stuck["account"], stuck["resets_at"]) == (
        "account_quota", {"id": one, "name": "work"}, 1800000000.0,
    )
    # The turn it was at ends as stuck, with the reason by its code; there is no second, empty turn after it.
    journal = await _json(client.get(f"/console/sessions/{session_id}/journal"))
    turns = [item for item in journal["entries"] if item["type"] == "turn"]
    assert len(turns) == 1 and turns[0]["end"] == "blocked" and turns[0]["code"] == "account_quota"


async def test_one_that_asks_for_a_sign_in_offline_is_stuck_and_its_account_is_not_blamed(at) -> None:
    host, client, driver = at
    driver.kind = replace(KIND, asks_sign_in_offline=True)
    one = await _with_key(client, "key-one", name="work")
    session_id = await _familiar(client, "Shop site", account=one)
    steps = driver.environment["FAKE_ACP_STEPS"]
    driver.environment["FAKE_ACP_STEPS"] = json.dumps(["error " + json.dumps({"code": -32000, "message": "Authentication required"})])
    commission = await _worked(host, session_id, "blocked")
    stuck = await host.task_agents.stuck_on_runtime(commission)
    assert (stuck["code"], stuck["account"]) == ("account_or_network", {"id": one, "name": "work"})
    accounts = (await _json(client.get("/console/runtimes/fake/accounts")))["accounts"]
    assert "needs_login" not in [account["state"] for account in accounts if account["id"] == one]
    # The network is back: told to go on, it does.
    driver.environment["FAKE_ACP_STEPS"] = steps
    assert await host.tell(commission.id, "go on")
    assert (await wait_status(host, commission.id, "done", timeout=30)).runtime == "fake"


def test_the_pages_have_words_for_whatever_is_the_matter_with_an_account() -> None:
    from nekopower.host.runtimes import ACCOUNT_REFUSALS

    languages = sorted((Path(__file__).parents[3] / "frontend/plugin-manager/src/i18n/agency").glob("*.ts"))
    assert languages
    for language in languages:
        said = language.read_text(encoding="utf-8")
        assert [code for code in sorted(ACCOUNT_REFUSALS) if f"{code}: '" not in said] == [], language.name


async def test_work_no_one_named_a_runtime_for_goes_to_the_built_in_one_where_nobody_is_signed_in(at) -> None:
    host, _client, driver = at
    driver.environment["FAKE_ACP_AUTH"] = "required"
    await host.set_default_runtime("fake")
    commission_id = (await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")).commission_id
    done = await wait_status(host, commission_id, "done", timeout=30)
    assert done.runtime == "builtin"
    (fallback,) = [event for event in await host.ledger.events(commission_id) if event.type == "runtime_fallback"]
    assert (fallback.payload["wanted"], fallback.payload["runtime"]) == ("fake", "builtin")
    # It keeps no account of the runtime it did not go to.
    assert (await host.ledger.get_session(done.session_id)).account == ""
    # Nothing is the matter with the runtime: signed in to, it has the next one at once.
    del driver.environment["FAKE_ACP_AUTH"]
    again = (await host.dispatch("sort the books", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, again, "done", timeout=30)).runtime == "fake"


async def test_what_was_begun_with_an_account_waits_for_the_user_to_sign_in_and_goes_on_then(at) -> None:
    host, client, driver = at
    await host.set_default_runtime("fake")
    first = (await host.dispatch("sort the photos", lanlan_name="Lan", lang="en")).commission_id
    session_id = (await wait_status(host, first, "done", timeout=30)).session_id
    # Signed out since, with its process gone (one that is up is not asked again).
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    await host.task_agents.runtime_instance("fake").let_go_of("own")
    driver.environment["FAKE_ACP_SESSIONS"] = "close"
    driver.environment["FAKE_ACP_AUTH"] = "required"
    commission = await _worked(host, session_id, "blocked")
    # Nobody named the runtime, but what was said is there: another does not take it over by itself.
    stuck = await host.task_agents.stuck_on_runtime(commission)
    assert (stuck["wanted"], stuck["code"], stuck["account"]["id"]) == ("fake", "account_needs_login", "own")
    assert (await _json(client.get("/console/runtimes/fake/accounts")))["accounts"][0]["state"] == "needs_login"

    del driver.environment["FAKE_ACP_AUTH"]
    assert await host.tell(commission.id, "I am signed in again")
    assert (await wait_status(host, commission.id, "done", timeout=30)).runtime == "fake"


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------


async def test_the_list_of_runtimes_says_what_is_known_of_each_program_and_its_accounts(at) -> None:
    host, client, driver = at
    driver.fitness = lambda: {"version": "2.1.0", "min_version": "2.0.0", "problem": None}
    listed = {item["name"]: item for item in (await _json(client.get("/console/runtimes")))["runtimes"]}
    assert listed["builtin"]["accounts"] is None and listed["builtin"]["problem"] is None
    # dsh is not installed in this test; it says so by the code, and is given no accounts.
    assert listed["dsh"]["accounts"] is None and listed["dsh"]["version"] is None
    assert listed["fake"]["accounts"] == {
        "subscription": "many", "key": True, "quota": "after_session",
        "key_fields": [{"name": "key", "required": True}, {"name": "base_url", "required": False}],
        "count": 1, "default": "own", "signed_in": "unknown",
    }
    assert (listed["fake"]["version"], listed["fake"]["min_version"], listed["fake"]["problem"]) == ("2.1.0", "2.0.0", None)
    # Nothing was started to say so.
    assert driver.sessions() == []


async def test_the_page_of_a_runtime_says_how_the_user_signs_in_to_the_program_they_have(at) -> None:
    _host, client, _driver = at
    shown = (await _json(client.get("/console/runtimes/fake")))["runtime"]["installation"]["sign_in"]
    assert "login" in shown["command"] and shown["then"] == "/login" and "FAKE_ACP_ACCOUNT" not in shown["command"]


async def test_accounts_are_listed_changed_and_removed_through_the_console(at) -> None:
    _host, client, driver = at
    base = "/console/runtimes/fake/accounts"
    assert (await client.get(base, headers={TOKEN_HEADER: "another"})).status_code == 403
    assert (await _json(client.get("/console/runtimes/nowhere/accounts"), 404))["code"] == "no_runtime"
    assert (await _json(client.get("/console/runtimes/dsh/accounts"), 400))["code"] == "accounts_none"

    begun = await _json(client.post(base, json={"login": "subscription", "name": "mine", "understood": True}))
    # No window could be opened here: the user is given what to paste, and what to do there after it.
    assert begun["window"] is False and "login" in begun["command"] and begun["then"] == "/login"
    assert begun["account"]["name"] == "mine"
    kept = await _json(client.post(base, json={"login": "key", "key": "sk-secret", "base_url": "https://models.test"}))
    everything = await client.get(base)
    assert "sk-secret" not in everything.text and len(everything.json()["accounts"]) == 3
    account_id = kept["account"]["id"]
    assert (await _json(client.patch(f"{base}/{account_id}", json={"name": "paid"})))["account"]["name"] == "paid"
    changed = await _json(client.post(f"{base}/{account_id}/login", json={"key": "sk-another"}))
    assert changed["account"]["id"] == account_id and "then" not in changed

    for request, status, code, more in (
        (client.post(base, json={"login": "key"}), 400, "account_key_missing", {"field": "key"}),
        (client.post(base, json={"login": "key", "key": "k", "base_url": "ftp://x"}), 400, "account_bad_url", {}),
        (client.post(base, json={"login": "both"}), 400, "bad_text", {"field": "login"}),
        (client.post(base, json={"login": "key", "key": "k", "name": 3}), 400, "bad_text", {"field": "name"}),
        (client.patch(f"{base}/own", json={"name": "x"}), 409, "account_own", {}),
        (client.patch(f"{base}/{account_id}", json={}), 400, "bad_text", {"field": "name"}),
        (client.delete(f"{base}/own"), 409, "account_own", {}),
        (client.delete(f"{base}/nowhere"), 404, "no_account", {}),
        (client.post(f"{base}/nowhere/check"), 404, "no_account", {}),
    ):
        refused = await _json(request, status)
        assert refused["code"] == code and {key: refused.get(key) for key in more} == more
    aside = driver.accounts._root() / account_id / "projects.before-sharing"
    aside.mkdir(parents=True)
    left = await _json(client.delete(f"{base}/{account_id}"))
    assert len(left["accounts"]) == 2
    # What was put aside of its sessions is the user's: it stays, and the page is told where.
    assert [Path(path).name for path in left["kept"]] == [aside.name] and Path(left["kept"][0]).is_dir()
    assert left["kept_later"] is False and left["undeleted"] is None


async def test_a_page_that_is_open_hears_of_an_account_renamed_or_removed(at, monkeypatch) -> None:
    """What a session's row shows of it changed: the row is newer, and the stream sends it."""
    host, client, _driver = at
    # (However many of them the page of the account tells of.)
    monkeypatch.setattr(familiar_accounts, "_LOOKED_AT", 0)
    one = await _with_key(client, "key-one", name="work")
    mine, another = await _familiar(client, "Shop site", account=one), await _familiar(client, "Garden", account="own")
    before, untouched = await _row(client, mine), await _row(client, another)
    hub = await host.journal_hub()
    page = await hub.connect([], None)

    async def told() -> dict[str, Any]:
        """The next row the page is sent that is newer than what it read."""
        async with asyncio.timeout(20):
            while True:
                note = await page.next(20)
                for row in note.data["sessions"] if note is not None and note.event == "sessions" else ():
                    if row["rev"] > before["rev"]:
                        return row

    await _json(client.patch(f"/console/runtimes/fake/accounts/{one}", json={"name": "paid"}))
    sent = await told()
    assert (sent["id"], sent["account"]) == (mine, {"id": one, "name": "paid", "key": True})
    renamed = await _row(client, mine)
    assert renamed["account"] == {"id": one, "name": "paid", "key": True} and renamed["rev"] > before["rev"]
    await _json(client.delete(f"/console/runtimes/fake/accounts/{one}"))
    sent = await told()
    assert (sent["id"], sent["account"]["gone"]) == (mine, True)
    hub.disconnect(page)
    removed = await _row(client, mine)
    assert removed["account"]["gone"] is True and removed["rev"] > renamed["rev"]
    assert (await _row(client, another))["rev"] == untouched["rev"]


async def test_an_account_is_one_of_the_runtime_it_was_kept_with(at) -> None:
    """What was said in a session is gone, and the runtime new work goes to is another by now."""
    host, client, _driver = at
    one = await _with_key(client, "key-one")
    kept = await host.ledger.get_session(await _familiar(client, "Shop site", account=one))
    account_for = host.task_agents._account_for
    assert await account_for(kept, "fake", None) == one
    assert await account_for(replace(kept, runtime="other", wanted_runtime=None, account="theirs"), "fake", None) == "own"


async def test_an_account_at_work_is_not_removed_and_says_who_works_with_it(at) -> None:
    host, client, driver = at
    base = "/console/runtimes/fake/accounts"
    one = await _with_key(client, "key-one")
    session_id = await _familiar(client, "Shop site", account=one)
    driver.environment["FAKE_ACP_STEPS"] = json.dumps(["sleep 30"])
    commission_id = await _begun(host, session_id)
    await wait_status(host, commission_id, "working", timeout=30)
    (used,) = [item for item in (await _json(client.get(base)))["accounts"] if item["id"] == one]
    assert [(item["session_id"], item["state"]) for item in used["used_by"]] == [(session_id, "working")]
    name = used["used_by"][0]["name"]
    refused = await _json(client.delete(f"{base}/{one}"), 409)
    assert refused["code"] == "account_in_use"
    assert [(item["session_id"], item["name"]) for item in refused["used_by"]] == [(session_id, name)]
    await _json(client.post(f"/console/commissions/{commission_id}/stop"))


# ---------------------------------------------------------------------------
# How long, and how many messages
# ---------------------------------------------------------------------------


async def test_the_limits_of_work_are_set_each_by_itself_and_hold_for_what_begins_after(at, monkeypatch) -> None:
    host, client, _driver = at
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 14400)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    assert await _json(client.get("/console/work-limit")) == {
        "success": True, "seconds": {"value": 14400, "set": None, "default": 14400, "min": 1800, "max": 144000},
        "messages": {"value": 60, "set": None, "default": 60, "min": 10, "max": 600},
    }
    changed = await _json(client.post("/console/work-limit", json={"messages": 25}))
    assert (changed["messages"]["value"], changed["messages"]["set"], changed["seconds"]["set"]) == (25, 25, None)
    changed = await _json(client.post("/console/work-limit", json={"seconds": 3600}))
    assert (changed["messages"]["value"], changed["seconds"]["value"]) == (25, 3600)
    for body, code, field in (
        ({}, "not_a_number", "seconds"), ({"messages": "9"}, "not_a_number", "messages"),
        ({"seconds": True}, "not_a_number", "seconds"), ({"messages": 9}, "out_of_range", "messages"),
        ({"seconds": 1799, "messages": 30}, "out_of_range", "seconds"),
    ):
        refused = await _json(client.post("/console/work-limit", json=body), 400)
        assert (refused["code"], refused["field"]) == (code, field)
    # Refused as a whole: the half of it that was right was not set either.
    assert (await _json(client.get("/console/work-limit")))["messages"]["value"] == 25

    from nekopower.host.work_limit import WorkLimitStore

    assert await WorkLimitStore(host.paths.work_limit_json).get() == {"messages": 25, "seconds": 3600}
    session_id = await _familiar(client, "Shop site")
    seen: list[tuple[float, int]] = []
    from nekopower.acp.driver import AcpRuntime

    begin = AcpRuntime._count_from

    def noted(self: Any, session: Any, standing: Any) -> None:
        begin(self, session, standing)
        seen.append((session.meter.seconds_allowed, session.meter.messages_allowed))

    monkeypatch.setattr(AcpRuntime, "_count_from", noted)
    await _worked(host, session_id)
    assert seen == [(3600.0, 25)]
    # Back to the default, and only what was named.
    changed = await _json(client.post("/console/work-limit", json={"seconds": None}))
    assert (changed["seconds"]["value"], changed["seconds"]["set"], changed["messages"]["set"]) == (14400, None, 25)
    await _json(client.post("/console/work-limit", json={"messages": None}))
    assert not host.paths.work_limit_json().exists()
