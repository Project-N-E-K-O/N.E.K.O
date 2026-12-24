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
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, usage
from tests.unit.nekopower.host_fakes import make_host, scripted_runtime, wait_status, wait_until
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

    async def not_taken(commission_id: str, *, reason: str, notify: bool, run: int | None) -> Any:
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
