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

"""The routes of the agency over a real host (``app/agent_server/api_console.py``), and the plugin server passing the stream on.

docs/design/nekopower-agency/03-session-journal-and-stream.md section 13, the stream passed on and
work handed in the agency; and what the agency sends beside what it always did (``question_id`` with a sentence,
``then_stop`` with an answer, ``run`` with a stop): without it, as it always was.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.nekopower_settings import QUESTION_HELD_WHILE_SEEN_SECONDS
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, usage
from tests.unit.nekopower.host_fakes import make_host, outbox, scripted_runtime, untold, wait_status, wait_until
from tests.unit.nekopower.test_host_dsh_wiring import Installation

TOKEN = "token-of-this-launch"
HEADERS = {TOKEN_HEADER: TOKEN}


async def a_model() -> dict[str, Any]:
    return {"model": "agent-model", "base_url": "http://models.test/v1", "api_key": "k"}


@pytest.fixture
async def agency(tmp_path: Path) -> Any:
    """``(client, host, llm)``: a client of the routes, the host behind them, the model its sessions talk to."""
    llm = ScriptedLLM([])
    host = make_host(
        tmp_path, None, task_agent_model=a_model, runtime_factory=scripted_runtime(lambda spec: llm),
        dsh=Installation(installed=False),
    )

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        yield client, host, llm
    await host.shutdown()


async def _session(client: httpx.AsyncClient, name: str = "Moving") -> str:
    made = await client.post("/console/familiars", json={"name": name, "lanlan_name": "Lan"}, headers=HEADERS)
    assert made.status_code == 200, made.text
    return made.json()["session_id"]


async def test_words_are_looked_for_and_a_session_is_pinned_through_the_routes(agency):
    client, host, llm = agency
    llm.turns.extend([[say("Sorted the crates."), finish()]])
    sid = await _session(client)
    handed = await client.post(f"/console/sessions/{sid}/commissions", json={"text": "sort it by weight"}, headers=HEADERS)
    await wait_status(host, handed.json()["commission_id"], "done", "failed", "blocked")
    answer = await client.get("/console/journal/search", params={"q": "crates"}, headers=HEADERS)
    assert answer.status_code == 200, answer.text
    (found,) = answer.json()["found"]
    assert (found["session"], found["who"]["name"], found["total"], answer.json()["whole"], answer.json()["next"]) == (sid, "Moving", 1, True, None)
    assert [piece for piece in found["places"][0]["pieces"] if piece["found"]] == [{"text": "crates", "found": True}]
    for params in ({}, {"q": "  "}, {"q": "x" * 501}, {"q": "x", "offset": -1}):
        assert (await client.get("/console/journal/search", params=params, headers=HEADERS)).status_code == 400, params
    assert (await client.get("/console/journal/search", params={"q": "crates"})).status_code == 403

    async def pin(session: str, body: Any) -> int:
        return (await client.post(f"/console/sessions/{session}/pin", json=body, headers=HEADERS)).status_code

    assert [await pin(sid, {"pinned": True}), await pin(sid, {"pinned": 1}), await pin(sid, {}), await pin("nobody", {"pinned": True})] == [200, 400, 400, 404]
    (row,) = [row for row in (await client.get("/console/sessions", headers=HEADERS)).json()["sessions"] if row["id"] == sid]
    assert row["pinned_at"] is not None
    again = (await client.post(f"/console/sessions/{sid}/pin", json={"pinned": True}, headers=HEADERS)).json()
    assert again == {"success": True, "session": row}


async def test_work_is_handed_in_the_agency_and_read_back_through_the_routes(agency):
    client, host, llm = agency
    llm.turns.extend([[say("On it."), finish()]])
    sid = await _session(client)
    listed = (await client.get("/console/sessions", headers=HEADERS)).json()
    assert listed["success"] and listed["next"] is None and isinstance(listed["cursor"], int)
    assert sid in {row["id"] for row in listed["sessions"]}
    handed = await client.post(f"/console/sessions/{sid}/commissions", json={"text": "sort it by weight"}, headers=HEADERS)
    assert handed.status_code == 200, handed.text
    cid = handed.json()["commission_id"]
    await wait_status(host, cid, "done", "failed", "blocked")
    # The run that began with it, as the row says it: what a stop that means this one goes by.
    (row,) = [row for row in (await client.get("/console/sessions", headers=HEADERS)).json()["sessions"] if row["id"] == sid]
    assert isinstance(handed.json()["run"], int) and row["commission"]["run"] == handed.json()["run"]
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    outline = (await client.get(f"/console/sessions/{sid}/journal/outline", headers=HEADERS)).json()
    assert [turn["commission"] for turn in outline["turns"]] == [cid] and outline["turns"][0]["from"] == "user"
    page = (await client.get(f"/console/sessions/{sid}/journal", params={"limit": 80}, headers=HEADERS)).json()
    assert [entry["type"] for entry in page["entries"]][:2] == ["turn", "brief"] and page["before"] is None
    changes = (await client.get(f"/console/sessions/{sid}/journal", params={"since": 0}, headers=HEADERS)).json()
    assert {entry["id"] for entry in changes["entries"]} == {entry["id"] for entry in page["entries"]}
    read = await client.post(f"/console/sessions/{sid}/read", json={"cursor": max(e["rev"] for e in page["entries"])}, headers=HEADERS)
    assert read.json() == {"success": True}
    # Refused as the agency has words for it.
    assert (await client.get("/console/sessions/nobody/journal", headers=HEADERS)).json()["detail"]["code"] == "no_session"
    assert (await client.post(f"/console/sessions/{sid}/read", json={"cursor": "x"}, headers=HEADERS)).status_code == 400
    assert (await client.post(f"/console/sessions/{sid}/commissions", json={"text": " "}, headers=HEADERS)).status_code == 400
    # (The entry it says once more is named by its id, or not at all.)
    for again in (7, "c" * 129):
        assert (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "x", "again": again}, headers=HEADERS)).status_code == 400
    missing = await client.get(
        f"/console/sessions/{sid}/journal/content", params={"commission": cid, "seq": 1, "field": "result"}, headers=HEADERS
    )
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "no_full_text"
    # None of it without the token of this launch.
    assert (await client.get("/console/sessions")).status_code == 403


async def test_a_session_at_work_is_told_more_instead_of_handed_more(agency):
    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    llm.turns.extend([[held, say("ok"), finish()]])
    sid = await _session(client)
    first = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "one"}, headers=HEADERS)).json()
    await wait_status(host, first["commission_id"], "working")
    busy = await client.post(f"/console/sessions/{sid}/commissions", json={"text": "two"}, headers=HEADERS)
    gate.set()
    assert busy.status_code == 409 and busy.json()["detail"]["code"] == "session_busy"


async def test_a_sentence_said_with_no_question_seen_is_no_answer_to_one_and_without_it_as_before(agency):
    client, host, llm = agency
    llm.turns.extend(
        [[call("ask_user_question", {"questions": [{"id": "q1", "question": "Which file?", "options": [{"label": "a"}, {"label": "b"}]}]}), finish("tool_calls")]]
    )
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    asking = await wait_status(host, cid, "waiting_user")
    question = asking.question()
    assert question is not None
    # The user saw no question: not taken, and nothing of it is on record.
    refused = await client.post(f"/console/commissions/{cid}/tell", json={"text": "the second", "question_id": None}, headers=HEADERS)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "not_taken"
    assert not [event for event in await host.ledger.events(cid) if event.type in ("told", "answered", "tool_answered")]
    assert (await host.ledger.get(cid)).status == "waiting_user"
    # Said of the question the user saw: taken, as it always was without the field.
    taken = await client.post(f"/console/commissions/{cid}/tell", json={"text": "the second", "question_id": question["id"]}, headers=HEADERS)
    assert taken.status_code == 200


async def test_an_answer_with_then_stop_stops_the_run_that_asked_and_says_so(agency):
    client, host, llm = agency
    llm.turns.extend(
        [[call("ask_user_question", {"questions": [{"id": "q1", "question": "Go on?", "options": [{"label": "yes"}, {"label": "no"}]}]}), finish("tool_calls")]]
    )
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    asking = await wait_status(host, cid, "waiting_user")
    answered = await client.post(
        f"/console/commissions/{cid}/answer",
        json={"text": "no", "question_id": asking.question()["id"], "then_stop": True},
        headers=HEADERS,
    )
    assert answered.status_code == 200 and answered.json() == {"success": True, "stopped": True}
    assert (await host.ledger.get(cid)).status == "cancelled"
    assert (await client.post(f"/console/commissions/{cid}/answer", json={"text": "x", "then_stop": "yes"}, headers=HEADERS)).status_code == 400


async def test_an_answer_with_then_stop_is_stopped_all_the_same_where_the_page_goes_away_between_the_two(agency):
    client, host, llm = agency
    llm.turns.extend(
        [[call("ask_user_question", {"questions": [{"id": "q1", "question": "Go on?", "options": [{"label": "yes"}, {"label": "no"}]}]}), finish("tool_calls")]]
    )
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    asking = await wait_status(host, cid, "waiting_user")
    answer = host.answer
    answered, release = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> bool:
        taken = await answer(*args, **kwargs)
        answered.set()
        await release.wait()
        return taken

    host.answer = held
    posting = asyncio.ensure_future(
        client.post(
            f"/console/commissions/{cid}/answer",
            json={"text": "no", "question_id": asking.question()["id"], "then_stop": True},
            headers=HEADERS,
        )
    )
    await answered.wait()
    posting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await posting
    release.set()
    assert (await wait_status(host, cid, "cancelled", "done", "failed")).status == "cancelled"


async def test_a_stop_that_names_a_run_stops_that_one_and_no_later(agency):
    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    llm.turns.extend([[held, say("ok"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, cid, "working")
    row = next(item for item in (await client.get("/console/sessions", headers=HEADERS)).json()["sessions"] if item["id"] == sid)
    run = row["commission"]["run"]
    assert isinstance(run, int)
    late = await client.post(f"/console/commissions/{cid}/stop", json={"run": run + 10_000}, headers=HEADERS)
    assert late.status_code == 409 and (await host.ledger.get(cid)).status == "working"
    stopped = await client.post(f"/console/commissions/{cid}/stop", json={"run": run}, headers=HEADERS)
    gate.set()
    assert stopped.status_code == 200 and stopped.json() == {"success": True, "status": "cancelled", "stopped": True}
    # Without a run, as it always was.
    assert (await client.post("/console/commissions/nobody/stop", headers=HEADERS)).status_code == 404


async def _taken_up_anew(host: Any, commission_id: str) -> None:
    """End the run of a commission under way and begin another, on record; what works on it goes on."""
    for status in ("failed", "working"):
        assert (await host.ledger.transition(commission_id, status, reason="test")).applied


def _closed_task_agents(host: Any, monkeypatch: Any) -> list[str]:
    closed: list[str] = []
    abort = host.task_agents.abort

    async def noted(commission_id: str) -> Any:
        closed.append(commission_id)
        return await abort(commission_id)

    monkeypatch.setattr(host.task_agents, "abort", noted)
    return closed


async def test_a_stop_that_names_a_run_leaves_the_one_that_began_while_it_was_on_its_way(agency, monkeypatch):
    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    llm.turns.extend([[held, say("ok"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, cid, "working")
    # (Its start reads the ledger as well: it is through once its model is asked.)
    await wait_until(lambda: llm.requests, what="its model being asked")
    run = await host.run_of(cid)
    closed = _closed_task_agents(host, monkeypatch)
    get, raced = host.brain._ledger.get, False

    async def get_then_taken_up_anew(commission_id: str) -> Any:
        # The last thing the stop reads before it is written.
        nonlocal raced
        found = await get(commission_id)
        if not raced:
            raced = True
            await _taken_up_anew(host, cid)
        return found

    monkeypatch.setattr(host.brain._ledger, "get", get_then_taken_up_anew)
    try:
        late = await client.post(f"/console/commissions/{cid}/stop", json={"run": run}, headers=HEADERS)
        assert raced and late.status_code == 409 and late.json()["detail"]["code"] == "not_taken"
        assert ((await get(cid)).status, closed) == ("working", [])
        again = await client.post(f"/console/commissions/{cid}/stop", json={"run": await host.run_of(cid)}, headers=HEADERS)
    finally:
        gate.set()
    assert again.status_code == 200 and (await get(cid)).status == "cancelled" and closed == [cid]


async def test_an_answer_with_then_stop_leaves_the_run_that_began_since_it_was_taken(agency, monkeypatch):
    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    asks = call("ask_user_question", {"questions": [{"id": "q1", "question": "Go on?", "options": [{"label": "yes"}, {"label": "no"}]}]})
    llm.turns.extend([[asks, finish("tool_calls")], [held, say("ok"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    asking = await wait_status(host, cid, "waiting_user")
    closed = _closed_task_agents(host, monkeypatch)
    answer = host.answer

    async def then_taken_up_anew(*args: Any, **kwargs: Any) -> bool:
        taken = await answer(*args, **kwargs)
        await wait_status(host, cid, "working")
        await _taken_up_anew(host, cid)
        return taken

    monkeypatch.setattr(host, "answer", then_taken_up_anew)
    try:
        answered = await client.post(
            f"/console/commissions/{cid}/answer",
            json={"text": "no", "question_id": asking.question()["id"], "then_stop": True},
            headers=HEADERS,
        )
        # The answer is in, and the page is told that nothing was stopped.
        assert answered.status_code == 200 and answered.json() == {"success": True, "stopped": False, "status": "working", "code": "not_taken"}
        assert ((await host.ledger.get(cid)).status, closed) == ("working", [])
    finally:
        gate.set()


async def test_an_answer_with_then_stop_says_how_it_stands_where_it_came_to_its_end_by_itself(agency, monkeypatch):
    client, host, llm = agency
    asks = call("ask_user_question", {"questions": [{"id": "q1", "question": "Go on?", "options": [{"label": "yes"}, {"label": "no"}]}]})
    llm.turns.extend([[asks, finish("tool_calls")], [say("all done"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    asking = await wait_status(host, cid, "waiting_user")
    answer = host.answer

    async def then_over(*args: Any, **kwargs: Any) -> bool:
        taken = await answer(*args, **kwargs)
        await wait_status(host, cid, "done")
        return taken

    monkeypatch.setattr(host, "answer", then_over)
    answered = await client.post(
        f"/console/commissions/{cid}/answer",
        json={"text": "yes", "question_id": asking.question()["id"], "then_stop": True},
        headers=HEADERS,
    )
    assert answered.status_code == 200 and answered.json() == {"success": True, "stopped": False, "status": "done"}


# ---------------------------------------------------------------------------
# The plugin server passes the stream on (``plugin/server/routes/console_proxy.py``)
# ---------------------------------------------------------------------------


class _Upstream(httpx.AsyncByteStream):
    """An event stream that sends one piece, waits until it is let go on, sends another and ends."""

    def __init__(self, go_on: asyncio.Event) -> None:
        self.go_on = go_on
        self.closed = False

    async def __aiter__(self) -> Any:
        yield b"id: 7\nevent: sessions\ndata: {}\n\n"
        await self.go_on.wait()
        yield b": still here\n\n"

    async def aclose(self) -> None:
        self.closed = True


def _request(headers: dict[str, str], query: bytes = b"session=s1&after=3") -> Request:
    return Request(
        {
            "type": "http", "method": "GET", "path": "/console/stream", "query_string": query,
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        }
    )


async def test_the_plugin_server_passes_the_stream_on_a_piece_as_it_comes_with_where_the_browser_was(monkeypatch):
    from plugin.server.routes import console_proxy

    go_on = asyncio.Event()
    upstream = _Upstream(go_on)
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, stream=upstream)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(console_proxy, "_stream_http", lambda: client)
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "t")
    response = await console_proxy.stream_console(_request({"Last-Event-ID": "42"}))
    assert response.media_type == "text/event-stream" and response.headers["cache-control"] == "no-cache"
    (sent,) = asked
    assert sent.headers["last-event-id"] == "42" and sent.headers[TOKEN_HEADER] == "t"
    assert sent.url.params.get_list("session") == ["s1"] and sent.url.params["after"] == "3"
    pieces = response.body_iterator
    # The first piece is passed on while the agent process has not said its next.
    first = await asyncio.wait_for(pieces.__anext__(), 2.0)
    assert first.startswith(b"id: 7\n")
    go_on.set()
    assert await pieces.__anext__() == b": still here\n\n"
    with pytest.raises(StopAsyncIteration):
        await pieces.__anext__()
    # The agent process went away: so does the page's connection, and the one to it is closed.
    assert upstream.closed


async def test_the_plugin_server_closes_a_stream_that_says_nothing_for_too_long(monkeypatch):
    from plugin.server.routes import console_proxy

    upstream = _Upstream(asyncio.Event())
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=upstream))
    )
    monkeypatch.setattr(console_proxy, "_stream_http", lambda: client)
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "t")
    monkeypatch.setattr(console_proxy, "_STREAM_SILENCE_SECONDS", 0.05)
    response = await console_proxy.stream_console(_request({}, b""))
    pieces = response.body_iterator
    await pieces.__anext__()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pieces.__anext__(), 2.0)
    assert upstream.closed


async def test_the_plugin_server_passes_on_no_answer_that_is_not_an_event_stream(monkeypatch):
    from plugin.server.routes import console_proxy

    replies = iter(
        [
            httpx.Response(200, json={"not": "a stream"}),
            httpx.Response(403, json={"detail": {"code": "forbidden"}}),
        ]
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: next(replies)))
    monkeypatch.setattr(console_proxy, "_stream_http", lambda: client)
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "t")
    with pytest.raises(HTTPException) as refused:
        await console_proxy.stream_console(_request({"Last-Event-ID": "not a number"}))
    assert refused.value.status_code == 502
    told = await console_proxy.stream_console(_request({}))
    assert told.status_code == 403


async def test_a_stop_that_could_not_close_what_worked_fails_as_before_and_says_why(agency, monkeypatch):
    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    llm.turns.extend([[held, say("ok"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, cid, "working")

    async def half_stopped(commission_id: str, *, reason: str = "stopped", **_more: Any) -> Any:
        # Down as stopped first, as the host does; then closing what worked on it fails.
        await host.ledger.transition(commission_id, "cancelled", reason=reason)
        raise RuntimeError("the familiar did not close")

    monkeypatch.setattr(host, "abort", half_stopped)
    try:
        stopped = await client.post(f"/console/commissions/{cid}/stop", headers=HEADERS)
    finally:
        gate.set()
    assert stopped.status_code == 500
    assert stopped.json()["detail"] == {"code": "stop_unclosed", "status": "cancelled"}


async def test_a_stop_whose_cancel_the_plugin_server_did_not_take_is_not_said_to_be_stopped_where_its_run_is_named(agency, monkeypatch):
    from nekopower.host.task_brain import _CancelNotTaken

    client, host, llm = agency
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    llm.turns.extend([[held, say("ok"), finish()], [held, say("ok"), finish()]])
    working = []
    for name in ("Moving", "Packing"):
        sid = await _session(client, name)
        cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
        await wait_status(host, cid, "working")
        working.append(cid)

    async def not_taken(commission_id: str, *, reason: str, notify: bool, run: int | None, **_more: Any) -> Any:
        moved = await host.ledger.transition(commission_id, "cancelled", reason=reason)
        return moved.commission, True, _CancelNotTaken("the plugin server did not take the cancel of every run")

    monkeypatch.setattr(host.brain, "_stop", not_taken)
    plain, named = working
    try:
        as_before = await client.post(f"/console/commissions/{plain}/stop", headers=HEADERS)
        run = await host.run_of(named)
        stopped = await client.post(f"/console/commissions/{named}/stop", json={"run": run}, headers=HEADERS)
    finally:
        gate.set()
    # Not saying which run it means (the pages from before): how it stands, as it always was.
    assert as_before.status_code == 200 and as_before.json()["status"] == "cancelled"
    # Saying which (the agency's): not said to be stopped.
    assert stopped.status_code == 500
    assert stopped.json()["detail"] == {"code": "stop_unclosed", "status": "cancelled"}
    # Everywhere else it is passed over, as before.
    assert (await host.brain.abort(cid, reason="from the board")).status == "cancelled"


async def test_the_plugin_server_waits_for_the_first_line_no_longer_than_for_any(monkeypatch):
    from plugin.server.routes import console_proxy

    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(never))
    monkeypatch.setattr(console_proxy, "_stream_http", lambda: client)
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "t")
    monkeypatch.setattr(console_proxy, "_STREAM_SILENCE_SECONDS", 0.05)
    with pytest.raises(HTTPException) as refused:
        await asyncio.wait_for(console_proxy.stream_console(_request({})), 2.0)
    assert refused.value.status_code == 502
    # Its connections are its own: none the other console requests wait for.
    assert console_proxy._stream_http is not console_proxy._http


async def test_a_stream_lets_its_listener_go_where_the_page_went_before_its_first_piece():
    from app.agent_server.api_console import _LettingGo

    begun: list[bool] = []
    let_go: list[bool] = []

    async def pieces() -> Any:
        begun.append(True)
        yield "retry: 3000\n\n"

    async def gone(message: Any) -> None:
        # The page went as the headers were sent.
        raise OSError("the page went away")

    async def nothing() -> Any:
        return {"type": "http.disconnect"}

    told = _LettingGo(pieces(), on_end=lambda: let_go.append(True), media_type="text/event-stream")
    # (Told as the server tells it: the page is gone.)
    with pytest.raises(Exception):  # noqa: B017 - whichever way the server says the page went
        await told({"type": "http", "asgi": {"spec_version": "2.4"}}, nothing, gone)
    assert let_go == [True] and begun == []


async def test_the_plugin_server_closes_the_stream_it_passes_on_where_the_page_went_before_its_first_piece():
    from plugin.server.routes.console_proxy import _ClosingStream

    begun: list[bool] = []
    closed: list[bool] = []

    async def pieces() -> Any:
        begun.append(True)
        yield b"retry: 3000\n\n"

    async def close() -> None:
        closed.append(True)

    async def gone(message: Any) -> None:
        raise OSError("the page went away")

    async def nothing() -> Any:
        return {"type": "http.disconnect"}

    passed_on = _ClosingStream(pieces(), close=close, media_type="text/event-stream")
    with pytest.raises(Exception):  # noqa: B017 - whichever way the server says the page went
        await passed_on({"type": "http", "asgi": {"spec_version": "2.4"}}, nothing, gone)
    assert closed == [True] and begun == []


def test_the_plugin_server_serves_the_stream_with_what_passes_it_on():
    from plugin.server.routes import console_proxy

    (route,) = [each for each in console_proxy.router.routes if getattr(each, "path", "").endswith("/stream")]
    assert route.endpoint is console_proxy.stream_console and "GET" in route.methods


async def test_what_was_used_is_read_through_the_routes(tmp_path):
    # More than what every conversation begins with takes: while the session is open, what is left of it is the conversation.
    llm = ScriptedLLM([[say("On it."), usage(50_000), finish()]])
    host = make_host(
        tmp_path, None, task_agent_model=a_model, runtime_factory=scripted_runtime(lambda spec: llm),
        dsh=Installation(installed=False),
    )
    asked: list[Any] = []

    async def get_host() -> Any:
        return host

    async def free_quota(metered: bool | None) -> dict[str, Any]:
        asked.append(metered)
        return {"limited": True, "used": 3, "limit": 300, "exceeded": False}

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: TOKEN, free_quota=free_quota))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
        sid = await _session(client)
        handed = await client.post(f"/console/sessions/{sid}/commissions", json={"text": "sort it"}, headers=HEADERS)
        cid = handed.json()["commission_id"]
        await wait_until(lambda: llm.closed_streams == 1, what="the request being answered")
        await host.task_agents.settle()

        async def read(path: str, status: int = 200) -> dict[str, Any]:
            answered = await client.get(f"/console/{path}", headers=HEADERS)
            assert answered.status_code == status, answered.text
            return answered.json()

        meter = await read(f"sessions/{sid}/meter")
        assert meter["success"] and meter["kind"] == "builtin" and meter["allowance"]["commission"]["id"] == cid
        # The model is not the free one: its quota is nobody's to show, and is not asked for.
        assert meter["allowance"]["daily"] is None and asked == []
        assert (await read(f"sessions/{sid}/meter/context"))["parts"]["messages"] > 0
        week = await read("usage")
        assert len(week["days"]) == 7 and week["total"]["requests"] == 1
        assert week["daily"]["parts"] == [{"of": "requests", "used": 3, "limit": 300}] and asked == [None]
        [request] = (await read(f"usage/requests?session={sid}"))["requests"]
        assert request["commission"]["id"] == cid
        assert (await read("sessions/nobody/meter", 404))["detail"]["code"] == "no_session"
        assert (await read("sessions/nobody/meter/context", 404))["detail"]["code"] == "no_session"
        for wrong in ("usage?days=0", "usage?days=31", "usage/requests?days=0", "usage/requests?before=0", "usage/requests?limit=201"):
            await read(wrong, 400)
    await host.shutdown()


# ---------------------------------------------------------------------------
# A question the user has before their eyes is not passed on by her as well
# (03-session-journal-and-stream.md section 8.3)
# ---------------------------------------------------------------------------


def _asks() -> Any:
    return call("ask_user_question", {"questions": [{"id": "q1", "question": "Which box?", "options": [{"label": "a"}, {"label": "b"}]}]})


async def _asking(client: httpx.AsyncClient, host: Any, llm: Any, sid: str | None = None) -> tuple[str, str]:
    """Work handed over in the agency whose task agent asks the user something; its session and its id."""
    llm.turns.extend([[_asks(), finish("tool_calls")], [say("ok"), finish()]])
    sid = sid or await _session(client)
    handed = await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)
    cid = handed.json()["commission_id"]
    await wait_status(host, cid, "waiting_user")
    return sid, cid


async def _stored(host: Any, cid: str) -> list[Any]:
    """Her question that is on record and that she was not told yet."""
    return [item for item in await outbox(host, "question") if item.commission_id == cid]


def _told_her(host: Any) -> list[Any]:
    """What she is told from here on."""
    told: list[Any] = []

    async def send(item: Any) -> bool:
        told.append(item)
        return True

    host.outbox.attach(send)
    return told


async def _due_in(host: Any, cid: str) -> float:
    await wait_until(lambda: _stored(host, cid), what="the question being stored")
    (item,) = await _stored(host, cid)
    return item.next_attempt_at - item.created_at


async def test_a_question_the_user_sees_is_never_passed_on_by_her_where_it_is_answered_there(agency):
    client, host, llm = agency
    told = _told_her(host)
    sid = await _session(client)
    hub = await host.journal_hub()
    page = await hub.connect([sid], None, visible=True)
    _sid, cid = await _asking(client, host, llm, sid)
    # The page has it at once; that she has not said it is on record, and lasts longer than this process.
    assert await _due_in(host, cid) == QUESTION_HELD_WHILE_SEEN_SECONDS and not told
    question = (await host.ledger.get(cid)).question()["id"]
    answered = await client.post(
        f"/console/commissions/{cid}/answer", json={"question_id": question, "text": "a"}, headers=HEADERS
    )
    assert answered.status_code == 200
    await wait_status(host, cid, "done", "failed", "blocked")
    assert await _stored(host, cid) == []
    # Gone from the screen afterwards, there is nothing left to pass on.
    hub.disconnect(page)
    await asyncio.sleep(0)
    await host.outbox.flush()
    assert [item for item in told if item.kind == "question"] == []


@pytest.mark.parametrize("how", ["nobody", "hidden", "another session", "her own work"])
async def test_a_question_is_passed_on_at_once_wherever_it_is_not_sure_that_the_user_sees_it(agency, how):
    client, host, llm = agency
    told = _told_her(host)
    sid = await _session(client)
    hub = await host.journal_hub()
    if how != "nobody":
        await hub.connect(["elsewhere" if how == "another session" else sid], None, visible=how != "hidden")
    if how == "her own work":
        llm.turns.extend([[_asks(), finish("tool_calls")]])
        # In the session that is on the screen, but not handed over there.
        commission, _made = await host.ledger.create(
            lanlan_name="Lan", title="tidy", dispatch_text="tidy", source="dispatch", route="task_agent", session_id=sid
        )
        await host.task_agents.submit(commission)
        cid = commission.id
        await wait_status(host, cid, "waiting_user")
    else:
        _sid, cid = await _asking(client, host, llm, sid)
    await wait_until(lambda: [item for item in told if item.kind == "question"], what="her being told")
    (item,) = [item for item in told if item.kind == "question"]
    assert item.commission_id == cid and item.next_attempt_at == item.created_at


async def test_a_question_on_no_screen_any_more_is_passed_on_then_and_once(agency):
    client, host, llm = agency
    told = _told_her(host)
    questions = lambda: [item.commission_id for item in told if item.kind == "question"]  # noqa: E731
    sid = await _session(client)
    hub = await host.journal_hub()
    one, other, asleep = [await hub.connect([sid], None, visible=seen) for seen in (True, True, False)]
    _sid, cid = await _asking(client, host, llm, sid)
    # Another window still has it.
    hub.disconnect(one)
    await asyncio.sleep(0.05)
    assert hub.seen(sid) and questions() == [] and await _due_in(host, cid) == QUESTION_HELD_WHILE_SEEN_SECONDS
    # Nor is it said twice where the connection is let go of twice, as it is.
    hub.disconnect(other)
    hub.disconnect(other)
    await wait_until(questions, what="her being told")
    hub.disconnect(asleep)
    await asyncio.sleep(0.05)
    await host.outbox.flush()
    assert questions() == [cid]


async def test_a_question_left_alone_on_the_screen_is_passed_on_after_a_while(agency, monkeypatch):
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "QUESTION_HELD_WHILE_SEEN_SECONDS", 0.3)
    client, host, llm = agency
    told = _told_her(host)
    sid = await _session(client)
    await (await host.journal_hub()).connect([sid], None, visible=True)
    _sid, cid = await _asking(client, host, llm, sid)
    await wait_until(lambda: [item for item in told if item.kind == "question"], what="her being told")
    assert (await host.ledger.get(cid)).status == "waiting_user"


async def test_a_page_that_goes_as_a_question_is_put_has_it_passed_on(agency, monkeypatch):
    client, host, llm = agency
    told = _told_her(host)
    sid = await _session(client)
    hub = await host.journal_hub()
    page = await hub.connect([sid], None, visible=True)
    add = host.ledger.outbox_add

    async def gone_meanwhile(*args: Any, **kwargs: Any) -> int:
        if args[1] == "question":
            # It finds nothing to let go of yet.
            hub.disconnect(page)
            await asyncio.sleep(0.05)
        return await add(*args, **kwargs)

    monkeypatch.setattr(host.ledger, "outbox_add", gone_meanwhile)
    llm.turns.extend([[_asks(), finish("tool_calls")]])
    await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)
    await wait_until(lambda: [item for item in told if item.kind == "question"], what="her being told")


async def test_a_page_that_goes_as_a_question_is_put_has_it_passed_on_though_that_fails_at_first(agency, monkeypatch):
    """The question is on record by then, and held for the page: written once more, it is not held any longer."""
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    client, host, llm = agency
    told = _told_her(host)
    sid = await _session(client)
    hub = await host.journal_hub()
    page = await hub.connect([sid], None, visible=True)
    add, let_go, failed = host.ledger.outbox_add, host.ledger.outbox_let_go, []

    async def gone_meanwhile(*args: Any, **kwargs: Any) -> int:
        if args[1] == "question" and not failed:
            hub.disconnect(page)
            await asyncio.sleep(0.05)
        return await add(*args, **kwargs)

    async def fails_once(*args: Any) -> int:
        stored = await _stored(host, (await host.ledger.select())[0].id)
        if stored and not failed:
            failed.append(True)
            raise OSError("the disk is full")
        return await let_go(*args)

    monkeypatch.setattr(host.ledger, "outbox_add", gone_meanwhile)
    monkeypatch.setattr(host.ledger, "outbox_let_go", fails_once)
    llm.turns.extend([[call("report", {"status": "waiting", "summary": "Which box?"}), finish("tool_calls")]])
    await client.post(f"/console/sessions/{sid}/commissions", json={"text": "tidy"}, headers=HEADERS)
    await wait_until(lambda: [item for item in told if item.kind == "question"], what="her being told")
    assert failed and len([item for item in told if item.kind == "question"]) == 1


async def test_what_could_not_be_delivered_to_her_waits_as_it_did_when_the_page_goes(agency):
    client, host, llm = agency
    sid = await _session(client)
    _sid, cid = await _asking(client, host, llm, sid)
    assert await _due_in(host, cid) == 0
    (item,) = await _stored(host, cid)
    await host.ledger.outbox_mark_failed(item.id, "unreachable", item.created_at + 300)
    assert await host.ledger.outbox_let_go([sid]) == 0
    assert (await _stored(host, cid))[0].next_attempt_at == item.created_at + 300


@pytest.mark.parametrize("remote", [False, True])
async def test_a_page_says_that_its_window_is_on_the_screen_and_is_believed_only_where_it_can_answer(agency, monkeypatch, remote):
    client, host, _llm = agency
    monkeypatch.setattr("app.agent_server.api_console.is_remote_backend_deployment", lambda: remote)
    hub = await host.journal_hub()
    asked: list[bool] = []

    async def connect(sessions: Any, after: Any, *, visible: bool = False) -> Any:
        asked.append(visible)
        raise HTTPException(503, "enough")

    monkeypatch.setattr(hub, "connect", connect)
    for said in ({"visible": "true"}, {"visible": "false"}, {}):
        await client.get("/console/stream", params={"session": "s1", **said}, headers=HEADERS)
    assert asked == [not remote, False, False]


# ---------------------------------------------------------------------------
# What waits for its turn can be taken back
# ---------------------------------------------------------------------------


async def _behind_another(client: httpx.AsyncClient, host: Any, llm: Any, monkeypatch: Any) -> tuple[str, str, asyncio.Event]:
    """Work handed to one session while another has the only place: its session and its id, and what lets the other go."""
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    monkeypatch.setattr(host.task_agents, "_max_concurrent", 1)
    llm.turns.extend([[held, say("ok"), finish()]])
    first, sid = await _session(client), await _session(client, "Packing")
    other = (await client.post(f"/console/sessions/{first}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, other, "working")
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "weigh them"}, headers=HEADERS)).json()["commission_id"]
    await wait_until(lambda: cid in host.task_agents._queue, what="the other waiting for a place")
    return sid, cid, gate


async def _briefs(client: httpx.AsyncClient, sid: str) -> list[dict[str, Any]]:
    page = (await client.get(f"/console/sessions/{sid}/journal", params={"limit": 80}, headers=HEADERS)).json()
    return [entry for entry in page["entries"] if entry["type"] == "brief"]


async def test_a_word_to_one_that_waits_is_taken_back_and_its_task_agent_never_hears_it(agency, monkeypatch):
    client, host, llm = agency
    sid, cid, gate = await _behind_another(client, host, llm, monkeypatch)
    for text in ("the kitchen first", "and the study", "the kitchen first"):
        assert (await client.post(f"/console/commissions/{cid}/tell", json={"text": text, "question_id": None}, headers=HEADERS)).status_code == 200
    given, *said = await _briefs(client, sid)
    assert given["given"] is True and [entry["text"] for entry in said] == ["the kitchen first", "and the study", "the kitchen first"]
    hub = await host.journal_hub()
    page = await hub.connect([sid], None)
    take = lambda entry: client.post(f"/console/commissions/{cid}/take-back", json={"entry": entry}, headers=HEADERS)  # noqa: E731

    async def on_record(entry: dict[str, Any]) -> bool:
        # As a page asks that lost the answer: for the one row, wherever the commission is by then.
        seq = int(entry["id"].rpartition(":")[2])
        params = {"after": seq - 1, "limit": 1}
        found = (await client.get(f"/console/commissions/{cid}/events", params=params, headers=HEADERS)).json()["items"]
        return bool(found) and found[0]["seq"] == seq

    assert await on_record(said[0])
    assert (await take(said[0]["id"])).status_code == 200
    assert [await on_record(entry) for entry in said] == [False, True, True]
    await wait_until(lambda: [note for note in list(page.queue._queue) if note.event == "removed"], what="the page being told")
    # Once is all there is to take back; nor is anything else a word of the user's.
    for entry in (said[0]["id"], given["id"], f"{cid}:999"):
        refused = await take(entry)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "begun", entry
    for entry in ("x", f"other:{said[1]['id'].rpartition(':')[2]}", 7):
        assert (await take(entry)).status_code == 400
    assert [entry["text"] for entry in await _briefs(client, sid)] == ["weigh them", "and the study", "the kitchen first"]
    llm.turns.extend([[say("ok"), finish()], [say("ok"), finish()]])
    gate.set()
    await wait_status(host, cid, "done", "failed", "blocked")
    heard = next(str(request) for request in llm.requests if "weigh them" in str(request))
    assert heard.count("and the study") == 1 and heard.count("the kitchen first") == 1
    # In the order the journal has them: the first of the two went.
    assert heard.index("and the study") < heard.index("the kitchen first")
    # It has begun: what it was told is not to be had back.
    late = await take(said[1]["id"])
    assert late.status_code == 409 and late.json()["detail"]["code"] == "begun"
    # Which is said of both, and only what is on record tells them apart: also once it went to another session.
    await host.ledger.update(cid, session_id=await _session(client, "Elsewhere"))
    assert [await on_record(entry) for entry in said] == [False, True, True]


async def test_a_word_that_could_not_be_put_on_record_as_taken_back_is_still_said(agency, monkeypatch):
    client, host, llm = agency
    sid, cid, gate = await _behind_another(client, host, llm, monkeypatch)
    try:
        for text in ("the kitchen first", "and the study"):
            await client.post(f"/console/commissions/{cid}/tell", json={"text": text}, headers=HEADERS)
        _given, word, _other = await _briefs(client, sid)

        async def full(*_args: Any) -> bool:
            raise OSError("disk full")

        monkeypatch.setattr(host.ledger, "take_back_said", full)
        with pytest.raises(OSError):
            await host.take_back(cid, int(word["id"].rpartition(":")[2]))
        assert untold(host, cid) == ["the kitchen first", "and the study"]
    finally:
        gate.set()


async def test_a_word_said_to_an_earlier_run_is_not_taken_back_for_the_same_words_that_wait_now(agency, monkeypatch):
    client, host, llm = agency
    _sid, cid, gate = await _behind_another(client, host, llm, monkeypatch)
    try:
        # What that run was told is on record, and nothing of it waits any more.
        said = await host.ledger.to_tell_add(cid, "said", "the kitchen first", noted=("told", {"text": "the kitchen first"}))
        await host.ledger.to_tell_settle({said.id: ("taken", "", None)})
        assert await host.tell(cid, "the kitchen first")
        earlier, now = [event.seq for event in await host.ledger.events(cid) if event.type == "told"]
        assert not await host.take_back(cid, earlier)
        assert untold(host, cid) == ["the kitchen first"]
        assert await host.take_back(cid, now)
        assert not untold(host, cid) and await host.ledger.to_tell_waiting(cid) == []
    finally:
        gate.set()


@pytest.mark.parametrize("on_record", [True, False])
async def test_a_word_is_taken_back_as_it_is_on_record_though_who_asked_is_gone(agency, monkeypatch, on_record):
    client, host, llm = agency
    sid, cid, gate = await _behind_another(client, host, llm, monkeypatch)
    try:
        await client.post(f"/console/commissions/{cid}/tell", json={"text": "the kitchen first"}, headers=HEADERS)
        _given, word = await _briefs(client, sid)
        plain, write = host.ledger.run, host.ledger.take_back_said
        begun, going_on = threading.Event(), threading.Event()

        async def held(work: Any, **more: Any) -> Any:
            def on_its_thread(conn: Any) -> Any:
                begun.set()
                going_on.wait(10)
                if not on_record:
                    raise OSError("disk full")
                return work(conn)

            return await plain(on_its_thread, **more)

        async def slow(*args: Any) -> bool:
            monkeypatch.setattr(host.ledger, "run", held)
            return await write(*args)

        monkeypatch.setattr(host.ledger, "take_back_said", slow)
        asking = asyncio.ensure_future(host.take_back(cid, int(word["id"].rpartition(":")[2])))
        try:
            await wait_until(begun.is_set, what="the ledger writing it")
            asking.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asking
        finally:
            monkeypatch.setattr(host.ledger, "run", plain)
            going_on.set()
        left = [] if on_record else ["the kitchen first"]
        await wait_until(lambda: untold(host, cid) == left, what="what is said to it still")
        assert [entry["text"] for entry in await _briefs(client, sid)] == ["weigh them", *left]
        # That is how it stays.
        assert untold(host, cid) == [row.text for row in await host.ledger.to_tell_waiting(cid)] == left
    finally:
        gate.set()


async def _taken_up_again(agency: Any, monkeypatch: Any, *said: str, ends: str = "failed") -> tuple[Any, ...]:
    """One that had failed (or got stuck), of which the user says more while another has the only place."""
    client, host, llm = agency
    monkeypatch.setattr(host.task_agents, "_max_concurrent", 1)
    sid = await _session(client, "Packing")
    report = call("report", {"status": ends, "summary": "the scales are locked"})
    llm.turns.extend([[report, finish("tool_calls")], [say("so it is"), finish()]])
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "weigh them"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, cid, ends)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    gate, asked = asyncio.Event(), asyncio.Event()

    async def held() -> None:
        asked.set()
        await gate.wait()

    llm.turns[:] = [[held, say("ok"), finish()]]
    first = await _session(client)
    other = (await client.post(f"/console/sessions/{first}/commissions", json={"text": "one"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, other, "working")
    # On record as at work before it asks the model: a test that counts the
    # requests from here on is not to count that one.
    await wait_until(asked.is_set, what="the other's request to the model")
    before = await _as_it_stands(client, host, sid, cid)
    for text in said:
        assert (await client.post(f"/console/commissions/{cid}/tell", json={"text": text}, headers=HEADERS)).status_code == 200
    await wait_until(lambda: cid in host.task_agents._queue, what="it waiting for a place")
    return client, host, llm, sid, cid, gate, before


async def _as_it_stands(client: httpx.AsyncClient, host: Any, sid: str, cid: str) -> Any:
    """What anybody sees of how a commission went, but for how new it is."""
    page = (await client.get(f"/console/sessions/{sid}/journal", params={"limit": 80}, headers=HEADERS)).json()
    stands = await host.ledger.get(cid)
    return (
        [{name: value for name, value in entry.items() if name != "rev"} for entry in page["entries"]],
        (stands.status, stands.status_reason, stands.ended_at), await host.run_of(cid), await host.ledger.stuck_on_runtime(cid),
    )


@pytest.mark.parametrize("ends", ["failed", "blocked"])
async def test_what_it_is_taken_up_again_for_is_taken_back_and_it_stands_as_before(agency, monkeypatch, ends):
    client, host, llm, sid, cid, gate, before = await _taken_up_again(agency, monkeypatch, "try the other scales", ends=ends)
    page = (await client.get(f"/console/sessions/{sid}/journal", params={"limit": 80}, headers=HEADERS)).json()["entries"]
    # Until it begins, a page has that it waits, with the words it can be taken back by.
    said, waits = page[-2:]
    assert (said["text"], said["turn"], waits["type"], waits["code"], waits["turn"]) == ("try the other scales", None, "notice", "queued", None)
    hub = await host.journal_hub()
    listens = await hub.connect([sid], None)
    take = lambda: client.post(f"/console/commissions/{cid}/take-back", json={"entry": said["id"]}, headers=HEADERS)  # noqa: E731
    assert (await take()).status_code == 200
    assert await _as_it_stands(client, host, sid, cid) == before
    assert cid not in host.task_agents._queue and untold(host, cid) == [] and await host.ledger.to_tell_waiting(cid) == []
    await wait_until(lambda: [note for note in list(listens.queue._queue) if note.event == "removed"], what="the page being told")
    assert (await take()).status_code == 409
    # Nothing of it is begun as the place comes free; and said again, it goes on with that alone.
    asked = len(llm.requests)
    gate.set()
    await wait_until(lambda: not host.task_agents.running, what="the other being done")
    assert len(llm.requests) == asked and (await host.ledger.get(cid)).status == ends
    llm.turns.extend([[say("ok"), finish()]])
    assert await host.tell(cid, "try the small ones")
    await wait_status(host, cid, "done")
    heard = str(llm.requests[-1])
    assert "try the small ones" in heard and "try the other scales" not in heard


async def test_what_the_host_has_it_go_on_for_is_not_given_up_with_a_sentence_said_besides(agency, monkeypatch):
    """The user has what it changed merged, and it clashes: it is taken up again for that. What they say then and take back is all that goes."""
    client, host, llm, sid, cid, gate, _before = await _taken_up_again(agency, monkeypatch, "try the other scales", ends="blocked")
    agents = host.task_agents
    said = lambda: [entry["id"] for entry in page if entry["type"] == "brief" and entry["turn"] is None]  # noqa: E731
    page = await _briefs(client, sid)
    assert await host.take_back(cid, int(said()[0].rpartition(":")[2]))
    assert await agents._put_down(cid, "host", "what it changed clashes: merge it") and await agents._take_up_again(cid)
    assert await host.tell(cid, "and the small ones")
    page = await _briefs(client, sid)
    assert await host.take_back(cid, int(said()[0].rpartition(":")[2]))
    assert (await host.ledger.get(cid)).status == "queued" and list(agents._queue) == [cid]
    llm.turns.extend([[say("ok"), finish()]])
    gate.set()
    await wait_status(host, cid, "done")
    assert "what it changed clashes: merge it" in str(llm.requests[-1]) and "and the small ones" not in str(llm.requests[-1])


async def test_what_was_not_said_before_is_shown_so_again_to_a_page_that_saw_it_wait(agency, monkeypatch):
    """Taken up again it is to be said, and so shown no more as not said; that taken back, it is as it was, and newer than what the page has."""
    client, host, _llm, sid, cid, gate, _before = await _taken_up_again(agency, monkeypatch, "try the other scales")
    try:
        (seq,) = [int(entry["id"].rpartition(":")[2]) for entry in await _briefs(client, sid) if entry["turn"] is None]
        assert await host.take_back(cid, seq)
        # Left over from a run that did not take it, by the end it came to.
        left = await host.ledger.to_tell_add(cid, "said", "mind the glass", noted=("told", {"text": "mind the glass"}))
        for status in ("queued", "failed"):
            await host.ledger.transition(cid, status, reason="the scales are locked")

        async def shown() -> tuple[int, bool]:
            (entry,) = [each for each in await _briefs(client, sid) if each["text"] == "mind the glass"]
            return entry["rev"], entry.get("unsaid") is True

        ended, unsaid = await shown()
        assert unsaid
        assert await host.tell(cid, "try again")
        await wait_until(lambda: cid in host.task_agents._queue, what="it waiting for a place")
        waits, unsaid = await shown()
        assert waits > ended and not unsaid
        again = max(event.seq for event in await host.ledger.events(cid) if event.type == "told")
        assert again != left.event_seq and await host.take_back(cid, again)
        now, unsaid = await shown()
        assert now > waits and unsaid
    finally:
        gate.set()


async def test_what_is_said_to_one_at_work_is_shown_as_not_heard_until_it_is_and_can_be_taken_back_until_then(agency, monkeypatch):
    """All of it by the ledger: that it is not heard yet, that it is gone, and why it is not to be had back."""
    client, host, llm = agency
    gates = [asyncio.Event(), asyncio.Event()]

    def held(gate: asyncio.Event) -> Any:
        async def waits() -> None:
            await gate.wait()

        return waits

    def looks() -> Any:
        return call("todo_write", {"todos": [{"content": "look", "status": "in_progress"}]})

    llm.turns.extend([[say("Looking. "), held(gates[0]), looks(), finish("tool_calls")], [held(gates[1]), say("ok"), finish()]])
    sid = await _session(client)
    cid = (await client.post(f"/console/sessions/{sid}/commissions", json={"text": "sort them"}, headers=HEADERS)).json()["commission_id"]

    async def begun() -> bool:
        return any(entry["turn"] for entry in await _briefs(client, sid))

    await wait_until(begun, what="its turn having begun")

    async def shown() -> dict[str, bool]:
        return {entry["text"]: entry.get("unheard") is True for entry in await _briefs(client, sid)}

    async def told(since: int) -> tuple[list[dict[str, Any]], int]:
        found = (await client.get(f"/console/sessions/{sid}/journal", params={"since": since}, headers=HEADERS)).json()["entries"]
        return found, max([since, *(entry["rev"] for entry in found)])

    async def takes_back(text: str) -> httpx.Response:
        return await client.post(f"/console/commissions/{cid}/take-back", json={"entry": ids[text]}, headers=HEADERS)

    try:
        for text in ("by weight", "the small ones first", "and label them"):
            assert (await client.post(f"/console/commissions/{cid}/tell", json={"text": text}, headers=HEADERS)).status_code == 200
        assert await shown() == {"sort them": False, "by weight": True, "the small ones first": True, "and label them": True}
        ids = {entry["text"]: entry["id"] for entry in await _briefs(client, sid)}
        detail = (await client.get(f"/console/commissions/{cid}", headers=HEADERS)).json()
        assert detail["unheard"] == [int(ids[text].rpartition(":")[2]) for text in ("by weight", "the small ones first", "and label them")]
        _all, cursor = await told(0)
        assert (await takes_back("by weight")).json() == {"success": True}
        # A page that has it in its turn is told that it is gone; one that is opened now never hears of it.
        (gone,), cursor = await told(cursor)
        assert (gone["id"], gone["gone"], gone["text"], "unheard" in gone) == (ids["by weight"], True, "", False)
        assert gone["turn"] is not None and "by weight" not in await shown()
        # Its runtime says nothing in time: it is said, and that is what the user is told.
        runtime = host.task_agents._runtime_of(host.task_agents._sessions[cid])

        async def says_nothing(*_args: Any) -> None:
            return None

        with monkeypatch.context() as patched:
            patched.setattr(runtime, "withdraw", says_nothing)
            patched.setattr("config.nekopower_settings.TAKE_BACK_ANSWER_SECONDS", 0.05)
            kept = await takes_back("the small ones first")
        assert (kept.status_code, kept.json()["detail"]["code"]) == (409, "kept")
        gates[0].set()
        await wait_until(lambda: len(llm.requests) == 2, what="it being at its next request")

        async def heard() -> bool:
            return not any((await shown()).values())

        await wait_until(heard, what="it being shown that it heard them")
        now, _cursor = await told(cursor)
        assert {entry["text"] for entry in now if entry["type"] == "brief"} == {"the small ones first", "and label them"}
        late = await takes_back("and label them")
        assert (late.status_code, late.json()["detail"]["code"]) == (409, "begun")
    finally:
        for gate in gates:
            gate.set()
    await wait_status(host, cid, "done")
    said = str(llm.requests[-1])
    assert "by weight" not in said and said.count("the small ones first") == 1 and said.count("and label them") == 1


async def test_one_that_has_more_to_go_on_with_waits_on_until_the_last_of_it_is_taken_back(agency, monkeypatch):
    client, host, _llm, sid, cid, gate, before = await _taken_up_again(agency, monkeypatch, "try the other scales", "and the small ones")
    try:
        ids = [entry["id"] for entry in await _briefs(client, sid) if entry["turn"] is None]
        for entry, left in zip(ids, (["and the small ones"], []), strict=True):
            assert (await client.post(f"/console/commissions/{cid}/take-back", json={"entry": entry}, headers=HEADERS)).status_code == 200
            assert untold(host, cid) == left and (cid in host.task_agents._queue) is bool(left)
        assert await _as_it_stands(client, host, sid, cid) == before
    finally:
        gate.set()


@pytest.mark.parametrize("meanwhile", ["said-before", "stopped", "not-written", "a-place-is-free", "woken", "woken-late"])
async def test_what_happens_as_what_it_is_taken_up_again_for_is_taken_back(agency, monkeypatch, meanwhile):
    """Nothing said is lost, nothing taken back is heard, and it is started for nothing; it keeps its place meanwhile."""
    client, host, llm, sid, cid, gate, before = await _taken_up_again(agency, monkeypatch, "try the other scales")
    agents, writes = host.task_agents, host.ledger.take_back_going_on
    (word,) = [entry for entry in await _briefs(client, sid) if entry["turn"] is None]
    seq = int(word["id"].rpartition(":")[2])

    async def woken() -> None:
        # As one that is due is handed to what waits for a place (``_hand_over``).
        wake, _refusal = await host.ledger.wake_add(
            session_id=sid, commission_id=next(iter(agents._sessions)), note="the time has come", due_at=time.time() + 3600, pending_max=9, daily_max=9,
        )
        agents._untold.woken(cid, "the time has come", await host.ledger.wakes_fire([wake.id], into=cid))

    async def pending() -> list[str]:
        return [wake.note for wake in await host.ledger.wakes_pending(session_id=sid)]

    async def writing(*args: Any, **more: Any) -> Any:
        assert list(agents._queue) == [cid]
        if meanwhile == "said-before":
            assert await host.tell(cid, "and the small ones")
        elif meanwhile == "stopped":
            await host.abort(cid)
        elif meanwhile == "not-written":
            raise OSError("disk full")
        elif meanwhile == "a-place-is-free":
            gate.set()
            await wait_until(lambda: not agents.running, what="the other being done")
        elif meanwhile == "woken-late":
            await woken()
        return await writes(*args, **more)

    monkeypatch.setattr(host.ledger, "take_back_going_on", writing)
    llm.turns.extend([[say("ok"), finish()], [say("ok"), finish()]])
    if meanwhile == "woken":
        # What a wake request brought goes along with it: there is that to go on with.
        await woken()
    if meanwhile == "not-written":
        with pytest.raises(OSError):
            await host.take_back(cid, seq)
    else:
        assert await host.take_back(cid, seq) is (meanwhile != "stopped")
    if meanwhile in ("stopped", "a-place-is-free", "woken-late"):
        gate.set()
        await wait_until(lambda: not agents.running, what="the other being done")
        assert cid not in agents._queue and (await host.ledger.get(cid)).status == ("cancelled" if meanwhile == "stopped" else "failed")
        assert not any("try the other scales" in str(request) for request in llm.requests) and untold(host, cid) == []
        if meanwhile != "stopped":
            entries, *stands = await _as_it_stands(client, host, sid, cid)
            # (That it was handed something is told as it is of any other that something was handed to.)
            assert ([entry for entry in entries if entry.get("code") != "woken"], *stands) == before
        if meanwhile == "woken-late":
            # Too late to go along with it: it is for whatever the session is at next, as one that is due right after is.
            for _ in range(200):
                if await pending():
                    break
                await asyncio.sleep(0.01)
            assert await pending() == ["the time has come"]
        return
    assert list(agents._queue) == [cid]
    gate.set()
    await wait_status(host, cid, "done")
    heard = str(llm.requests[-1])
    left = {"not-written": "try the other scales", "woken": "the time has come"}.get(meanwhile, "and the small ones")
    assert heard.count(left) == 1 and (meanwhile == "not-written" or "try the other scales" not in heard)
    # Gone on with, and not told once more what it is.
    assert heard.count(f"Commission {cid}") == 1 and await pending() == []


async def test_nothing_of_its_session_goes_ahead_of_one_whose_sentence_is_being_taken_back(agency, monkeypatch):
    """It may keep its turn: what could not be written is still to be said."""
    client, host, llm, sid, cid, gate, _before = await _taken_up_again(agency, monkeypatch, "try the other scales")
    agents, other = host.task_agents, next(iter(host.task_agents._sessions))
    seq = int(next(entry for entry in await _briefs(client, sid) if entry["turn"] is None)["id"].rpartition(":")[2])
    # As a time that is set for a session files one (``_run_cron_job``).
    filed, _made = await host.ledger.create(
        lanlan_name="Neko", title="the pans", dispatch_text="weigh the pans", source="cron", route="task_agent", session_id=sid,
    )
    behind = filed.id
    assert await agents.submit(filed)
    await wait_until(lambda: list(agents._queue) == [cid, behind], what="both waiting for a place")
    asked = len(llm.requests)
    llm.turns.extend([[say("ok"), finish()], [say("ok"), finish()]])

    async def writing(*_args: Any, **_more: Any) -> Any:
        gate.set()
        await wait_status(host, other, "done")
        await wait_until(lambda: other not in agents._sessions, what="the place being free")
        await asyncio.sleep(0.1)
        assert list(agents._queue) == [cid, behind] and not agents._sessions
        raise OSError("disk full")

    monkeypatch.setattr(host.ledger, "take_back_going_on", writing)
    with pytest.raises(OSError):
        await host.take_back(cid, seq)
    await wait_status(host, cid, "done")
    await wait_status(host, behind, "done")
    first, second = (str(request) for request in llm.requests[asked:])
    assert "try the other scales" in first and "weigh the pans" not in first and "weigh the pans" in second


async def test_what_is_said_right_after_what_it_is_taken_up_again_for_was_taken_back_takes_it_up_anew(agency, monkeypatch):
    """Or two are taken back at once: one after the other, as the ledger has them, whoever asked first."""
    client, host, llm, sid, cid, gate, before = await _taken_up_again(agency, monkeypatch, "try the other scales", "and the small ones")
    seqs = [int(entry["id"].rpartition(":")[2]) for entry in await _briefs(client, sid) if entry["turn"] is None]
    assert await asyncio.gather(*(host.take_back(cid, seq) for seq in seqs)) == [True, True]
    assert not host.task_agents._queue and await _as_it_stands(client, host, sid, cid) == before
    assert await host.tell(cid, "try the other scales")
    (seq,) = [int(entry["id"].rpartition(":")[2]) for entry in await _briefs(client, sid) if entry["turn"] is None]
    begun, going_on, plain = threading.Event(), threading.Event(), host.ledger.run

    async def held(work: Any, **more: Any) -> Any:
        def on_its_thread(conn: Any) -> Any:
            begun.set()
            assert going_on.wait(10), "it was to be written once more had been said"
            return work(conn)

        monkeypatch.setattr(host.ledger, "run", plain)
        return await plain(on_its_thread, **more)

    monkeypatch.setattr(host.ledger, "run", held)
    taking = asyncio.ensure_future(host.take_back(cid, seq))
    await wait_until(begun.is_set, what="the ledger writing it")
    telling = asyncio.ensure_future(host.tell(cid, "try the red ones"))
    await asyncio.sleep(0.05)
    going_on.set()
    assert await taking and await telling
    llm.turns.extend([[say("ok"), finish()]])
    gate.set()
    await wait_status(host, cid, "done")
    heard = str(llm.requests[-1])
    assert "try the red ones" in heard and "try the other scales" not in heard and heard.count(f"Commission {cid}") == 1


async def test_one_whose_sentence_is_taken_back_as_the_host_shuts_down_is_put_down_as_what_is_queued_then(agency, monkeypatch):
    """There is more it was to go on with: it waits for the next host, as it would have, and the commission is not left queued."""
    import sqlite3

    client, host, _llm, sid, cid, gate, _before = await _taken_up_again(agency, monkeypatch, "try the other scales", "and the small ones")
    first = next(entry for entry in await _briefs(client, sid) if entry["turn"] is None)
    writes, shuts = host.ledger.take_back_going_on, []

    async def writing(*args: Any, **more: Any) -> Any:
        gate.set()
        shuts.append(asyncio.ensure_future(host.shutdown()))
        await wait_until(lambda: host.task_agents._closed, what="the host shutting down")
        return await writes(*args, **more)

    monkeypatch.setattr(host.ledger, "take_back_going_on", writing)
    assert await host.take_back(cid, int(first["id"].rpartition(":")[2]))
    await shuts[0]
    with contextlib.closing(sqlite3.connect(host.ledger.path)) as conn:
        assert conn.execute("SELECT status, status_reason FROM commissions WHERE id = ?", (cid,)).fetchone() == ("failed", "the host was shut down")
        waits = conn.execute("SELECT text FROM to_tell WHERE commission_id = ? AND state = 'waiting'", (cid,)).fetchall()
    assert waits == [("and the small ones",)]


async def test_a_commission_taken_back_before_it_began_is_stopped_and_gone_from_the_journal(agency, monkeypatch):
    client, host, llm = agency
    sid, cid, gate = await _behind_another(client, host, llm, monkeypatch)
    try:
        run = await host.run_of(cid)
        other = await client.post(f"/console/commissions/{cid}/take-back", json={"run": run + 1}, headers=HEADERS)
        assert other.status_code == 409 and other.json()["detail"]["code"] == "not_taken"
        taken = await client.post(f"/console/commissions/{cid}/take-back", json={"run": run}, headers=HEADERS)
        assert taken.status_code == 200 and taken.json()["stopped"] is True
        assert (await host.ledger.get(cid)).status == "cancelled" and cid not in host.task_agents._queue
        # Asked once more, by a page that lost the answer: the same; and it is on record as that.
        again = await client.post(f"/console/commissions/{cid}/take-back", json={"run": run}, headers=HEADERS)
        assert again.status_code == 200 and again.json()["stopped"] is True
        assert (await client.get(f"/console/commissions/{cid}", headers=HEADERS)).json()["status"] == "cancelled"
        outline = (await client.get(f"/console/sessions/{sid}/journal/outline", headers=HEADERS)).json()
        assert outline["turns"] == [] and outline["between"] == []
        assert (await client.post("/console/commissions/nobody/take-back", headers=HEADERS)).status_code == 404
    finally:
        gate.set()


async def test_a_commission_that_went_to_another_session_is_told_where_it_was_and_is_in_its_outline_no_more(agency):
    client, host, llm = agency
    llm.turns.extend([[say("On it."), finish()]])
    was, now = await _session(client), await _session(client, "Packing")
    cid = (await client.post(f"/console/sessions/{was}/commissions", json={"text": "tidy"}, headers=HEADERS)).json()["commission_id"]
    await wait_status(host, cid, "done", "failed", "blocked")
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    before = (await client.get(f"/console/sessions/{was}/journal/outline", headers=HEADERS)).json()
    assert [turn["commission"] for turn in before["turns"]] == [cid] and before["cursor"] >= before["turns"][0]["rev"]
    hub = await host.journal_hub()
    there, here = await hub.connect([was], None), await hub.connect([now], None)
    await host.ledger.update(cid, session_id=now)

    def heard(listener: Any) -> list[Any]:
        return [note for note in list(listener.queue._queue) if note.event == "removed"]

    await wait_until(lambda: heard(there), what="the move being told")
    assert [note.data for note in heard(there)] == [{"session": was}] and heard(here) == []
    after = (await client.get(f"/console/sessions/{was}/journal/outline", headers=HEADERS)).json()
    # As of a row that is newer than all a page has of it: it is known to be gone, and not only not there yet.
    assert after["turns"] == [] and after["cursor"] > before["cursor"]
