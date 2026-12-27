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

"""Codex (``nekopower.outside.ways.codex``): what is asked of its app-server, and what is made of its answers."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.codex import CodexWay

NOW = 1_800_000_000
DAY = 86_400
PLACE = Place(kind="codex", account="own", command=("codex",), environment={})


class Server:
    """Lists in the order it is asked for, two at a time; refuses the orders it does not know."""

    def __init__(self, *threads: dict[str, Any], knows: tuple[str, ...] = ("created_at", "updated_at", "recency_at")) -> None:
        self.threads, self.knows, self.orders = threads, knows, []

    async def ask(self, method: str, params: dict[str, Any], *, timeout: float = 0.0, missing: str = "gone") -> Any:
        if method != "thread/list":
            raise OutsideRefused("failed", "no rollout found")
        order = params.get("sortKey", "created_at")
        self.orders.append(order)
        if order not in self.knows:
            raise OutsideRefused("gone", "unknown variant")
        field = {"created_at": "createdAt", "updated_at": "updatedAt", "recency_at": "recencyAt"}[order]
        told = sorted((each for each in self.threads if each["archived"] == params["archived"]), key=lambda each: -each[field])
        at = int(params.get("cursor") or 0)
        return {"data": told[at : at + 2], "nextCursor": str(at + 2) if at + 2 < len(told) else None}


def thread(name: str, *, created: float, used: float, archived: bool = False) -> dict[str, Any]:
    at = NOW - int(used * DAY)
    return {"id": name, "cwd": "/w", "createdAt": NOW - int(created * DAY), "updatedAt": at, "recencyAt": at, "archived": archived}


def way(server: Server) -> CodexWay:
    class Talks:
        @contextlib.asynccontextmanager
        async def talk(self, _place: Any, _name: str, _begin: Any) -> Any:
            yield server

    return CodexWay(Talks())


@pytest.mark.parametrize("knows", [("created_at", "updated_at", "recency_at"), ("created_at", "updated_at")])
async def test_one_begun_long_ago_and_used_lately_is_listed(knows):
    server = Server(
        thread("new and unused", created=40, used=39), thread("newer and unused", created=35, used=34),
        thread("old and used", created=50, used=1), thread("older and used", created=60, used=2),
        thread("put away", created=70, used=3, archived=True), knows=knows,
    )
    told = await way(server).list(PLACE, since=NOW - 30 * DAY, limit=0, folders=(), archived=True)
    assert [row.foreign_id for row in told.rows] == ["old and used", "older and used", "put away"] and told.whole
    assert "created_at" not in server.orders


async def test_one_it_has_no_more_is_told_from_what_else_goes_wrong():
    for known, expected in ((("other",), "gone"), (("other", "mine"), "failed")):
        with pytest.raises(OutsideRefused) as refused:
            await way(Server(*(thread(name, created=1, used=1) for name in known))).stamp(PLACE, Listed("mine"))
        assert refused.value.code == expected


async def test_a_list_that_leads_to_the_same_place_again_ends():
    class Server:
        asked = 0

        async def ask(self, _method, _params, **_more):
            self.asked += 1
            assert self.asked < 5
            return {"data": [], "nextCursor": "same"}

    server = Server()
    # And what it did not come to is not taken for gone.
    assert await CodexWay(None)._sorted_by("recency_at", server, None, 0, False) == ([], False) and server.asked == 2


async def test_no_more_are_told_than_were_asked_for_the_archived_ones_among_them():
    server = Server(
        thread("a", created=9, used=1), thread("b", created=9, used=4), thread("c", created=9, used=6),
        thread("x", created=9, used=2, archived=True), thread("y", created=9, used=3, archived=True), thread("z", created=9, used=5, archived=True),
    )
    told = await way(server).list(PLACE, since=None, limit=3, folders=(), archived=True)
    assert [row.foreign_id for row in told.rows] == ["a", "x", "y"] and not told.whole


@pytest.mark.parametrize("answer", [{}, {"data": None}, {"data": {}}])
async def test_an_answer_without_a_list_is_not_one_with_nothing_in_it(answer):
    class Odd(Server):
        async def ask(self, method: str, params: dict[str, Any], **_more: Any) -> Any:
            return answer

    with pytest.raises(OutsideRefused) as refused:
        await way(Odd()).list(PLACE, since=None, limit=0, folders=(), archived=True)
    assert refused.value.code == "failed"
    told = await way(Server()).list(PLACE, since=None, limit=0, folders=(), archived=True)
    assert told.rows == () and told.whole


async def test_what_was_told_before_it_failed_is_not_told_twice():
    class Breaks(Server):
        """Has no list on the second page of the order that was asked for first."""

        async def ask(self, method: str, params: dict[str, Any], **more: Any) -> Any:
            if params.get("sortKey") == "recency_at" and params.get("cursor"):
                return {"data": None}
            return await super().ask(method, params, **more)

    server = Breaks(*(thread(f"t{number}", created=number, used=number) for number in range(1, 6)))
    told = await way(server).list(PLACE, since=None, limit=4, folders=(), archived=False)
    assert [row.foreign_id for row in told.rows] == ["t1", "t2", "t3", "t4"] and not told.whole
    told = await way(server).list(PLACE, since=None, limit=0, folders=(), archived=False)
    assert [row.foreign_id for row in told.rows] == ["t1", "t2", "t3", "t4", "t5"] and told.whole
