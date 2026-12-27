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

"""OpenCode (``nekopower.outside.ways.opencode``): what is made of what it exports."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from nekopower.outside import types as outside_types
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.opencode import OpenCodeWay, turns_in
from tests.fake_clock import patch_module_clock

AT = 1_800_000_000.0


def said(kind: str, number: int, **more: Any) -> dict[str, Any]:
    return {"id": f"m{number}", "type": kind, "time": {"created": int((AT + number) * 1000)}, **more}


def test_a_turn_that_never_said_it_was_over_was_cut_off_once_nothing_came_for_long():
    messages = [said("user", 1, text="fix it"), said("assistant", 2, content=[{"type": "text", "text": "on it"}])]
    assert [turn.end for turn in turns_in(messages, now=AT + 60)] == [None]
    assert [turn.end for turn in turns_in(messages, now=AT + 7200)] == ["stopped"]
    # One that did say so is over as it was, however long ago.
    assert [turn.end for turn in turns_in([*messages, said("idle", 3)], now=AT + 7200)] == ["done"]

async def test_that_nothing_came_for_long_moves_the_stamp(monkeypatch):
    class Service:
        async def ask(self, _method, _path, **_more):
            return {"data": {"id": "s", "time": {"updated": int(AT * 1000), "idle": None}}}

    class Talks:
        @contextlib.asynccontextmanager
        async def talk(self, *_args, **_more):
            yield Service()

    way, stamps = OpenCodeWay(Talks()), []
    place = Place("opencode", "own", ("opencode",), {})
    for later in (60, 1799, 1801, 3601, 90000):
        patch_module_clock(monkeypatch, outside_types, time=lambda later=later: AT + later)
        stamps.append(await way.stamp(place, Listed("s", title="", workdir="")))
    assert [stamps.index(stamp) for stamp in stamps] == [0, 0, 2, 3, 3]


async def test_a_list_that_leads_to_the_same_place_again_ends_and_is_not_whole():
    class Service:
        asked = 0

        async def ask(self, _method, _path, **_more):
            self.asked += 1
            assert self.asked < 5
            return {"data": [{"id": f"s{self.asked}", "title": "x", "time": {"updated": int(AT * 1000)}}], "cursor": {"next": "same"}}

    service = Service()

    class Talks:
        @contextlib.asynccontextmanager
        async def talk(self, *_args, **_more):
            yield service

    told = await OpenCodeWay(Talks()).list(Place("opencode", "own", ("opencode",), {}), since=None, limit=0, folders=(), archived=True)
    assert (len(told.rows), told.whole, service.asked) == (2, False, 2)


@pytest.mark.parametrize("answer", [{}, {"data": None}, {"data": {}}, None])
async def test_an_answer_without_a_list_is_not_one_with_nothing_in_it(answer):
    class Service:
        async def ask(self, _method, _path, **_more):
            return answer

    class Talks:
        @contextlib.asynccontextmanager
        async def talk(self, *_args, **_more):
            yield Service()

    with pytest.raises(OutsideRefused) as refused:
        await OpenCodeWay(Talks()).list(Place("opencode", "own", ("opencode",), {}), since=None, limit=0, folders=(), archived=True)
    assert refused.value.code == "failed"
