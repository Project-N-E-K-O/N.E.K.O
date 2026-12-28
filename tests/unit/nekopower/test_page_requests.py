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

"""What a page asked for and never heard back of (``nekopower.host.page_requests``), through the routes it asks by.

In each way it can be that no reply came: it never arrived, it was taken, the
host was started anew since, or it is still on its way.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from nekopower.host.ledger import TOLD_SINCE_REFUSAL
from nekopower.host.page_requests import PageRequests
from tests.unit.nekopower.fakes import finish, say
from tests.unit.nekopower.host_fakes import wait_status, wait_until
from tests.unit.nekopower.test_console_journal_routes import HEADERS, _asking, _session, agency  # noqa: F401

pytestmark = pytest.mark.integration_serial

N = "0f6c1f7e-1111-4222-8333-444455556666"


class Page:
    """A page, and the task agent of a session it has open: at work until it is let go."""

    def __init__(self, client: Any, host: Any, llm: Any) -> None:
        self.client, self.host, self.llm, self.gate = client, host, llm, asyncio.Event()

    async def post(self, path: str, **body: Any) -> tuple[int, dict[str, Any]]:
        answer = await self.client.post(f"/console{path}", json=body, headers=HEADERS)
        return answer.status_code, answer.json()

    async def at_work(self) -> None:
        self.sid = await _session(self.client)
        self.llm.turns.extend([[self.gate.wait, say("ok"), finish()], *([say("ok"), finish()] for _turn in range(4))])
        _status, handed = await self.post(f"/sessions/{self.sid}/commissions", text="tidy")
        self.cid = handed["commission_id"]
        await wait_until(lambda: self.llm.requests, what="it being at work")

    def asks(self, how: str) -> tuple[str, dict[str, Any]]:
        """Where this is asked, and with what."""
        if how == "start":
            return f"/sessions/{self.sid}/commissions", {"text": "the boxes"}
        return f"/commissions/{self.cid}/{how}", {"text": "the boxes"}

    async def settle(self, how: str) -> dict[str, Any]:
        status, reply = await self.post(f"/requests/{N}/settle", **({} if how == "start" else {"commission_id": self.cid}))
        assert status == 200
        return reply

    def started_anew(self) -> None:
        self.host.requests = PageRequests(self.host._request_on_record)

    async def said(self) -> list[dict[str, Any]]:
        read = (await self.client.get(f"/console/sessions/{self.sid}/journal", params={"limit": 80}, headers=HEADERS)).json()
        return [entry for entry in read["entries"] if entry["type"] == "brief" and entry["text"] == "the boxes"]

    def heard(self) -> int:
        return str(self.llm.requests[-1]).count("the boxes")


@pytest.fixture
async def tab(agency: Any) -> Any:  # noqa: F811
    made = Page(*agency)
    yield made
    made.gate.set()


async def _ready(tab: Page, how: str) -> None:
    if how == "start":
        tab.sid, tab.cid = await _session(tab.client), ""
        tab.llm.turns.extend([say("ok"), finish()] for _turn in range(3))
    else:
        await tab.at_work()


ALL = pytest.mark.parametrize("how", ["start", "tell", "redirect"])


@ALL
@pytest.mark.parametrize("anew", [False, True], ids=["", "started-anew"])
async def test_what_was_taken_is_known_as_that_and_shown_by_its_number(tab: Page, how: str, anew: bool) -> None:
    await _ready(tab, how)
    path, body = tab.asks(how)
    status, reply = await tab.post(path, request=N, **body)
    assert status == 200
    if anew:
        tab.started_anew()
    settled = await tab.settle(how)
    assert settled["state"] == "taken"
    if how == "start":
        assert (settled["commission_id"], settled["run"]) == (reply["commission_id"], reply["run"])
        tab.cid = reply["commission_id"]
    tab.gate.set()
    await wait_status(tab.host, tab.cid, "done")
    (said,) = await tab.said()
    assert said["request"] == N and said.get("run") == settled.get("run") and tab.heard() == 1 and N not in str(tab.llm.requests)


@ALL
async def test_what_never_came_is_not_taken_should_it_come_yet(tab: Page, how: str) -> None:
    await _ready(tab, how)
    assert (await tab.settle(how))["state"] == "not_taken"
    path, body = tab.asks(how)
    status, reply = await tab.post(path, request=N, **body)
    assert (status, reply["detail"]["code"]) == (409, "not_taken")
    # Said again by the user, it is another request.
    assert (await tab.post(path, request=N[::-1], **body))[0] == 200
    tab.gate.set()
    await wait_until(tab.said, what="it being on record")
    assert [said["request"] for said in await tab.said()] == [N[::-1]]


async def test_what_comes_twice_is_done_once_and_has_the_same_reply(tab: Page) -> None:
    await _ready(tab, "tell")
    path, body = tab.asks("tell")
    replies = await asyncio.gather(*(tab.post(path, request=N, **body) for _time in range(3)))
    assert replies == [(200, {"success": True})] * 3 and len(await tab.said()) == 1


@ALL
async def test_what_comes_again_to_a_host_that_was_started_anew_is_not_done_twice(tab: Page, how: str) -> None:
    await _ready(tab, how)
    path, body = tab.asks(how)
    reply = (await tab.post(path, request=N, **body))[1]
    tab.started_anew()
    status, again = await tab.post(path, request=N, **body)
    assert status == 200 and (how != "start" or (again["commission_id"], again["run"]) == (reply["commission_id"], reply["run"]))
    tab.gate.set()
    await wait_until(tab.said, what="it being on record")
    assert len(await tab.said()) == 1


async def test_the_run_is_the_one_that_began_with_it_whichever_is_under_way_by_now(tab: Page) -> None:
    """Taken back by the page, that one is stopped, and none that began since."""
    await _ready(tab, "start")
    path, body = tab.asks("start")
    reply = (await tab.post(path, request=N, **body))[1]
    tab.cid = reply["commission_id"]
    await wait_status(tab.host, tab.cid, "done")
    await tab.host.ledger.append_event(tab.cid, "status", {"from": "failed", "to": "queued"})
    tab.started_anew()
    assert await tab.host.run_of(tab.cid) != reply["run"] == (await tab.settle("start"))["run"]


async def test_the_reply_names_the_run_that_began_with_it_whatever_came_before_it_was_made(tab: Page, monkeypatch: Any) -> None:
    """Over, and taken up again, as the reply was made: that run is somebody else's."""
    await _ready(tab, "start")
    files = tab.host.commission_in_session

    async def filed(*args: Any, **values: Any) -> str:
        made = await files(*args, **values)
        await wait_status(tab.host, made, "done")
        await tab.host.ledger.append_event(made, "status", {"from": "failed", "to": "queued"})
        return made

    monkeypatch.setattr(tab.host, "commission_in_session", filed)
    path, body = tab.asks("start")
    reply = (await tab.post(path, request=N, **body))[1]
    (said,) = await tab.said()
    assert reply["run"] == said["run"] == (await tab.settle("start"))["run"] != await tab.host.run_of(reply["commission_id"])


@pytest.mark.parametrize("ways, state", [(("cancelled",), "not_taken"), (("failed",), "not_taken"), (("working", "cancelled"), "taken")])
async def test_work_no_task_agent_was_given_before_the_host_went_away_is_not_taken(tab: Page, ways: tuple[str, ...], state: str) -> None:
    """Down as stopped, or as failed, for the shutdown: by why it ended it does not look like work that was refused."""
    made, _new = await tab.host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent", request=N)
    for way in ways:
        await tab.host.ledger.transition(made.id, way, reason="the host was shut down")
    assert (await tab.settle("start"))["state"] == state


async def test_what_was_said_to_work_that_did_not_begin_yet_is_taken_it_is_told_once_that_is_taken_up_again(tab: Page) -> None:
    """The host went away before its turn came: failed, and what waits to be said to it does so still."""
    made, _new = await tab.host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    tab.cid = made.id
    await tab.host.ledger.to_tell_add(made.id, "said", "the boxes", noted=("told", {"text": "the boxes", "_request": N}))
    await tab.host.ledger.transition(made.id, "failed", reason="the host was shut down")
    assert [row.text for row in await tab.host.ledger.to_tell_waiting(made.id)] == ["the boxes"]
    assert (await tab.settle("tell"))["state"] == "taken"


@pytest.mark.parametrize("status, state", [("done", "not_taken"), ("failed", "taken")])
async def test_what_was_taken_and_is_not_heard_any_more_is_not_said_to_be(tab: Page, status: str, state: str) -> None:
    """The work was over before it was heard: what waits to be said to it is told nobody, unless it can be taken up again."""
    made, _new = await tab.host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    tab.cid = made.id

    async def said() -> dict[str, Any]:
        await tab.host.ledger.to_tell_add(made.id, "said", "the boxes", noted=("told", {"text": "the boxes", "_request": N}))
        return {"success": True}

    assert (await tab.host.requests.once(N, said, made.id))["success"]
    assert (await tab.settle("tell"))["state"] == "taken"
    for way in ("working", status):
        await tab.host.ledger.transition(made.id, way)
    assert (await tab.settle("tell"))["state"] == state


async def _last_row(tab: Page) -> int:
    return await tab.host.ledger.run(lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]))


@pytest.mark.parametrize("how", ["tell", "redirect"])
async def test_what_is_taken_back_goes_on_where_it_was_told_more_since(tab: Page, how: str) -> None:
    """From another window, as the page that takes it back did not hear of anything: it asks for that later, with what it had."""
    await _ready(tab, "tell")
    seen = await _last_row(tab)
    path, body = tab.asks(how)
    assert (await tab.post(path, request=N, **body))[0] == 200
    # (Nothing was here at all: whatever it was told is more than that.)
    for more in ({"seen": seen}, {"seen": seen, "own": [N[::-1]]}, {"seen": 0, "own": []}):
        status, reply = await tab.post(f"/commissions/{tab.cid}/take-back", **more)
        assert (status, reply["detail"]["code"]) == (409, "told_since")
    assert (await tab.host.ledger.get(tab.cid)).status not in ("cancelled", "failed", "done")
    # What was seen of that by then goes with it.
    assert (await tab.post(f"/commissions/{tab.cid}/take-back", seen=await _last_row(tab)))[0] == 200
    await wait_status(tab.host, tab.cid, "cancelled")


async def test_what_was_stopped_already_is_taken_back_whatever_it_was_told_before_that(tab: Page) -> None:
    """Told more and then stopped in another window: it is over, and what is in the input of the one that took it back stays there."""
    await _ready(tab, "tell")
    seen = await _last_row(tab)
    path, body = tab.asks("tell")
    assert (await tab.post(path, request=N, **body))[0] == 200
    # (It heard that: else nobody is told it any more as it stops, and it is not counted.)
    await tab.host.ledger.run(lambda conn: conn.execute("UPDATE to_tell SET state = 'taken' WHERE kind = 'said'"))
    assert (await tab.post(f"/commissions/{tab.cid}/stop"))[0] == 200
    await wait_status(tab.host, tab.cid, "cancelled")
    status, reply = await tab.post(f"/commissions/{tab.cid}/take-back", seen=seen, own=[])
    assert (status, reply.get("stopped")) == (200, True)


@pytest.mark.parametrize("kind, void", [("said", True), ("redirect", True), ("note", False), ("child", False)])
async def test_only_what_the_user_said_is_marked_as_theirs_to_have_back_as_nobody_is_told_it(tab: Page, kind: str, void: bool) -> None:
    ledger = tab.host.ledger
    made, _new = await ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    row = await ledger.to_tell_add(made.id, kind, "the boxes", noted=("told", {"text": "the boxes", "human": void}))
    await ledger.to_tell_settle({row.id: ("void", "gone", None)})
    ends = await ledger.run(lambda conn: [json.loads(each["payload"]) for each in conn.execute("SELECT payload FROM events WHERE type = 'waits_no_more'")])
    assert [each.get("void") for each in ends] == ([True] if void else [])


async def test_what_the_page_itself_had_said_before_goes_with_what_is_taken_back(tab: Page) -> None:
    """It did not hear of that being on record either: it knows that it had said it."""
    await _ready(tab, "tell")
    seen = await _last_row(tab)
    path, body = tab.asks("tell")
    assert (await tab.post(path, request=N, **body))[0] == 200
    assert (await tab.post(f"/commissions/{tab.cid}/take-back", seen=seen, own=[N]))[0] == 200


async def test_what_nobody_is_told_after_all_does_not_keep_what_is_taken_back(tab: Page) -> None:
    ledger = tab.host.ledger
    made, _new = await ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    for more in ({}, {"human": False}):
        await ledger.to_tell_add(made.id, "said" if not more else "note", "the boxes", noted=("told", {"text": "the boxes", **more}))
    # Asked in the transaction that stops it: nothing said comes between.
    assert (await ledger.transition(made.id, "cancelled", unless_told_since=(0, ()))).refusal == TOLD_SINCE_REFUSAL
    await ledger.run(lambda conn: conn.execute("UPDATE to_tell SET state = 'void' WHERE kind = 'said'"))
    assert (await ledger.transition(made.id, "cancelled", unless_told_since=(0, ()))).applied


async def test_an_answer_a_tool_was_given_is_more_as_well_from_the_moment_it_was(tab: Page) -> None:
    ledger = tab.host.ledger
    made, _new = await ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    seen = await _last_row(tab)
    await ledger.transition(made.id, "working")
    question = {"id": "q", "kind": "questions", "questions": []}
    await ledger.transition(made.id, "waiting_user", pending_question=json.dumps(question))
    waits = await _last_row(tab)
    # Asked, and not answered: nothing was said.
    assert not await ledger.run(lambda conn: ledger._told_since(conn, made.id, seen, ()))
    assert await ledger.to_tell_answer(made.id, "q", "the blue ones") is not None
    assert await ledger.run(lambda conn: ledger._told_since(conn, made.id, waits, ()))
    await ledger.run(lambda conn: conn.execute("UPDATE to_tell SET state = 'taken' WHERE kind = 'answer'"))
    assert not await ledger.run(lambda conn: ledger._told_since(conn, made.id, waits, ()))
    await ledger.append_event(made.id, "tool_answered", {"question_kind": "questions", "choice": "", "text": "the blue ones"})
    assert await ledger.run(lambda conn: ledger._told_since(conn, made.id, waits, ()))
    assert not await ledger.run(lambda conn: ledger._told_since(conn, made.id, waits + 9, ()))


@pytest.mark.parametrize("more", [{"seen": True}, {"seen": 1.5}, {"seen": -1}, {"seen": 2**70}, {"seen": 1, "own": "n"}, {"seen": 1, "own": [1]}, {"seen": 1, "own": ["n"] * 501}])
async def test_what_the_page_had_is_told_as_it_should_be(tab: Page, more: dict[str, Any]) -> None:
    await _ready(tab, "tell")
    assert (await tab.post(f"/commissions/{tab.cid}/take-back", **more))[0] == 400


@pytest.mark.parametrize("ways, state", [((), "taken"), (("cancelled",), "not_taken"), (("failed",), "not_taken"), (("working", "failed"), "taken")])
@pytest.mark.parametrize("anew", [False, True], ids=["", "started-anew"])
async def test_work_that_was_over_before_it_began_is_not_said_to_be_taken_whether_the_host_remembers_or_not(tab: Page, ways: tuple[str, ...], state: str, anew: bool) -> None:
    async def handed() -> dict[str, Any]:
        made, _new = await tab.host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent", request=N)
        return {"success": True, "commission_id": made.id, "run": await tab.host.run_of(made.id, first=True)}

    made = await tab.host.requests.once(N, handed)
    for way in ways:
        await tab.host.ledger.transition(made["commission_id"], way)
    if anew:
        tab.started_anew()
    assert (await tab.settle("start"))["state"] == state


async def test_work_handed_over_is_known_however_much_was_since(tab: Page) -> None:
    await _ready(tab, "start")
    path, body = tab.asks("start")
    reply = (await tab.post(path, request=N, **body))[1]
    for _commission in range(210):
        await tab.host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent")
    tab.started_anew()
    assert (await tab.settle("start"))["commission_id"] == reply["commission_id"]


async def test_what_was_taken_once_stays_so_where_it_was_to_be_said_again_and_was_not(tab: Page) -> None:
    """A copy of its session had it, and it was to be told the session itself, which was stopped before that."""
    await _ready(tab, "tell")
    path, body = tab.asks("tell")
    await tab.post(path, request=N, **body)
    tab.gate.set()
    await wait_status(tab.host, tab.cid, "done")

    def said_again(conn: Any) -> None:
        conn.execute(
            "INSERT INTO to_tell (commission_id, kind, text, event_seq, state, created_at) "
            "SELECT commission_id, kind, text, event_seq, 'void', created_at FROM to_tell WHERE text = ?", (body["text"],)
        )

    await tab.host.ledger.run(said_again)
    tab.started_anew()
    assert (await tab.settle("tell"))["state"] == "taken"


async def test_what_was_found_on_record_has_its_reply_where_it_comes_again(tab: Page) -> None:
    """Asked about first, of a host that was started since: known as taken, it is not turned away after that."""
    await _ready(tab, "tell")
    path, body = tab.asks("tell")
    await tab.post(path, request=N, **body)
    tab.started_anew()
    assert (await tab.settle("tell"))["state"] == "taken"
    assert (await tab.post(path, request=N, **body))[0] == 200 and len(await tab.said()) == 1


async def test_what_the_page_is_told_was_not_taken_is_not_heard_with_the_next_either(tab: Page, monkeypatch: Any) -> None:
    """What was stuck could not be taken up again with it. The page has it, to be said once more: then it is heard once."""
    from nekopower.runtime.core import InProcessRuntime

    async def goes_wrong() -> None:
        raise RuntimeError("the model went away")

    tab.sid = await _session(tab.client)
    tab.llm.turns.extend([[goes_wrong], *([say("ok"), finish()] for _turn in range(3))])
    tab.cid = (await tab.post(f"/sessions/{tab.sid}/commissions", text="tidy"))[1]["commission_id"]
    await wait_status(tab.host, tab.cid, "failed")
    await wait_until(lambda: not tab.host.task_agents.running, what="its session being let go")
    starts, tries = InProcessRuntime.start, []

    async def start(*args: Any, **values: Any) -> Any:
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("it did not come up")
        return await starts(*args, **values)

    monkeypatch.setattr(InProcessRuntime, "start", start)
    path, body = tab.asks("tell")
    assert (await tab.post(path, request=N, **body))[0] == 409 and len(tries) == 1
    assert (await tab.settle("tell"))["state"] == "not_taken"
    # Nor does it stand in the journal as if it had been heard; also not once that goes on.
    assert [(said.get("unheard"), said.get("unsaid")) for said in await tab.said()] == [(None, True)]
    await wait_status(tab.host, tab.cid, "failed")
    assert (await tab.post(path, request=N[::-1], **body))[0] == 200
    await wait_status(tab.host, tab.cid, "done")
    assert tab.heard() == 1 and [said.get("unsaid") for said in await tab.said()] == [True, None]


@pytest.mark.parametrize("how", ["start", "tell"])
async def test_what_became_of_what_was_said_in_another_program_is_not_for_a_page_on_another_computer(tab: Page, monkeypatch: Any, how: str) -> None:
    """As of whatever names its commission in the path (``told_there``)."""
    await _ready(tab, how)
    path, body = tab.asks(how)
    reply = (await tab.post(path, request=N, **body))[1]
    theirs = reply.get("commission_id") or tab.cid

    async def elsewhere(ids: Any) -> frozenset[str]:
        return frozenset(ids) & {theirs}

    monkeypatch.setattr(tab.host.outside.records, "elsewhere", elsewhere)
    asked = {} if how == "start" else {"commission_id": tab.cid}
    assert (await tab.post(f"/requests/{N}/settle", **asked))[1]["state"] == "taken"
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: True)
    status, refused = await tab.post(f"/requests/{N}/settle", **asked)
    assert (status, refused["detail"]["code"]) == (501, "remote_backend")
    # Of the host's own it is told, there as well.
    theirs = ""
    assert (await tab.post(f"/requests/{N}/settle", **asked))[1]["state"] == "taken"


async def test_what_the_host_refused_is_not_taken(tab: Page) -> None:
    await _ready(tab, "tell")
    tab.gate.set()
    await wait_status(tab.host, tab.cid, "done")
    path, body = tab.asks("tell")
    assert (await tab.post(path, request=N, **body))[0] == 409
    assert (await tab.settle("tell"))["state"] == "not_taken"


async def test_what_is_on_its_way_is_waited_for(tab: Page, monkeypatch: Any) -> None:
    await _ready(tab, "tell")
    tells, go, came = tab.host.tell, asyncio.Event(), asyncio.Event()

    async def slowly(*args: Any, **values: Any) -> bool:
        came.set()
        await go.wait()
        return await tells(*args, **values)

    monkeypatch.setattr(tab.host, "tell", slowly)
    path, body = tab.asks("tell")
    telling = asyncio.ensure_future(tab.post(path, request=N, **body))
    await came.wait()
    monkeypatch.setattr("nekopower.host.page_requests.SETTLE_WAIT_SECONDS", 0.01)
    assert (await tab.settle("tell"))["state"] == "going"
    monkeypatch.setattr("nekopower.host.page_requests.SETTLE_WAIT_SECONDS", 10)
    settling = asyncio.ensure_future(tab.settle("tell"))
    go.set()
    assert (await settling)["state"] == "taken" and (await telling)[0] == 200


async def test_an_answer_that_was_to_stop_it_says_whether_it_did(tab: Page) -> None:
    tab.sid, tab.cid = await _asking(tab.client, tab.host, tab.llm)
    assert (await tab.post(f"/commissions/{tab.cid}/answer", request=N, text="none", then_stop=True))[0] == 200
    settled = await tab.settle("answer")
    assert (settled["state"], settled["stopped"]) == ("taken", True)
    # Another question is answered elsewhere: that was not this page.
    assert (await tab.post(f"/requests/{N[::-1]}/settle", commission_id=tab.cid))[1]["state"] == "not_taken"


async def test_without_a_number_it_is_as_it_was(tab: Page) -> None:
    await _ready(tab, "tell")
    path, body = tab.asks("tell")
    assert [await tab.post(path, **body) for _time in range(2)] == [(200, {"success": True})] * 2
    assert len(await tab.said()) == 2 and not any("request" in said for said in await tab.said())
    for bad in ("short", 12345678, "x" * 65):
        assert (await tab.post(path, request=bad, **body))[0] == 400


async def test_a_task_agent_is_made_once_and_the_page_that_did_not_hear_of_it_is_told_which(tab: Page) -> None:
    form = {"name": "Ledger tool", "lanlan_name": "Lan"}
    replies = await asyncio.gather(*(tab.post("/familiars", request=N, **form) for _time in range(2)))
    (status, made), again = replies
    assert status == 200 and again == (status, made)
    _status, settled = await tab.post(f"/requests/{N}/settle")
    assert (settled["state"], settled["session_id"]) == ("taken", made["session_id"])

    # Refused, nobody was made by it, though one of that name is here.
    other = N[::-1]
    status, refused = await tab.post("/familiars", request=other, **form)
    assert (status, refused["detail"]["code"]) == (400, "name_taken")
    assert (await tab.post(f"/requests/{other}/settle"))[1]["state"] == "not_taken"

    # Asked about before it came, nobody is made should it come yet.
    late = f"{N[:-1]}7"
    assert (await tab.post(f"/requests/{late}/settle"))[1]["state"] == "not_taken"
    status, refused = await tab.post("/familiars", request=late, name="Garden", lanlan_name="Lan")
    assert (status, refused["detail"]["code"]) == (409, "not_taken")
    assert [project.name for project in await tab.host.space.list_projects()] == ["Ledger tool"]
