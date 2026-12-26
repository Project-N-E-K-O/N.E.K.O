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
from typing import Any

import pytest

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
        page = (await self.client.get(f"/console/sessions/{self.sid}/journal", params={"limit": 80}, headers=HEADERS)).json()
        return [entry for entry in page["entries"] if entry["type"] == "brief" and entry["text"] == "the boxes"]

    def heard(self) -> int:
        return str(self.llm.requests[-1]).count("the boxes")


@pytest.fixture
async def page(agency: Any) -> Any:  # noqa: F811
    made = Page(*agency)
    yield made
    made.gate.set()


async def _ready(page: Page, how: str) -> None:
    if how == "start":
        page.sid, page.cid = await _session(page.client), ""
        page.llm.turns.extend([say("ok"), finish()] for _turn in range(3))
    else:
        await page.at_work()


ALL = pytest.mark.parametrize("how", ["start", "tell", "redirect"])


@ALL
@pytest.mark.parametrize("anew", [False, True], ids=["", "started-anew"])
async def test_what_was_taken_is_known_as_that_and_shown_by_its_number(page: Page, how: str, anew: bool) -> None:
    await _ready(page, how)
    path, body = page.asks(how)
    status, reply = await page.post(path, request=N, **body)
    assert status == 200
    if anew:
        page.started_anew()
    settled = await page.settle(how)
    assert settled["state"] == "taken"
    if how == "start":
        assert (settled["commission_id"], settled["run"]) == (reply["commission_id"], reply["run"])
        page.cid = reply["commission_id"]
    page.gate.set()
    await wait_status(page.host, page.cid, "done")
    (said,) = await page.said()
    assert said["request"] == N and page.heard() == 1 and N not in str(page.llm.requests)


@ALL
async def test_what_never_came_is_not_taken_should_it_come_yet(page: Page, how: str) -> None:
    await _ready(page, how)
    assert (await page.settle(how))["state"] == "not_taken"
    path, body = page.asks(how)
    status, reply = await page.post(path, request=N, **body)
    assert (status, reply["detail"]["code"]) == (409, "not_taken")
    # Said again by the user, it is another request.
    assert (await page.post(path, request=N[::-1], **body))[0] == 200
    page.gate.set()
    await wait_until(page.said, what="it being on record")
    assert [said["request"] for said in await page.said()] == [N[::-1]]


async def test_what_comes_twice_is_done_once_and_has_the_same_reply(page: Page) -> None:
    await _ready(page, "tell")
    path, body = page.asks("tell")
    replies = await asyncio.gather(*(page.post(path, request=N, **body) for _time in range(3)))
    assert replies == [(200, {"success": True})] * 3 and len(await page.said()) == 1


async def test_what_the_host_refused_is_not_taken(page: Page) -> None:
    await _ready(page, "tell")
    page.gate.set()
    await wait_status(page.host, page.cid, "done")
    path, body = page.asks("tell")
    assert (await page.post(path, request=N, **body))[0] == 409
    assert (await page.settle("tell"))["state"] == "not_taken"


async def test_what_is_on_its_way_is_waited_for(page: Page, monkeypatch: Any) -> None:
    await _ready(page, "tell")
    tells, go, came = page.host.tell, asyncio.Event(), asyncio.Event()

    async def slowly(*args: Any, **values: Any) -> bool:
        came.set()
        await go.wait()
        return await tells(*args, **values)

    monkeypatch.setattr(page.host, "tell", slowly)
    path, body = page.asks("tell")
    telling = asyncio.ensure_future(page.post(path, request=N, **body))
    await came.wait()
    monkeypatch.setattr("nekopower.host.page_requests.SETTLE_WAIT_SECONDS", 0.01)
    assert (await page.settle("tell"))["state"] == "going"
    monkeypatch.setattr("nekopower.host.page_requests.SETTLE_WAIT_SECONDS", 10)
    settling = asyncio.ensure_future(page.settle("tell"))
    go.set()
    assert (await settling)["state"] == "taken" and (await telling)[0] == 200


async def test_an_answer_that_was_to_stop_it_says_whether_it_did(page: Page) -> None:
    page.sid, page.cid = await _asking(page.client, page.host, page.llm)
    assert (await page.post(f"/commissions/{page.cid}/answer", request=N, text="none", then_stop=True))[0] == 200
    settled = await page.settle("answer")
    assert (settled["state"], settled["stopped"]) == ("taken", True)
    # Another question is answered elsewhere: that was not this page.
    assert (await page.post(f"/requests/{N[::-1]}/settle", commission_id=page.cid))[1]["state"] == "not_taken"


async def test_without_a_number_it_is_as_it_was(page: Page) -> None:
    await _ready(page, "tell")
    path, body = page.asks("tell")
    assert [await page.post(path, **body) for _time in range(2)] == [(200, {"success": True})] * 2
    assert len(await page.said()) == 2 and not any("request" in said for said in await page.said())
    for bad in ("short", 12345678, "x" * 65):
        assert (await page.post(path, request=bad, **body))[0] == 400
