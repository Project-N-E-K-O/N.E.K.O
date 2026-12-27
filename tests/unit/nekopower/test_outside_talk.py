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

"""The programs that are asked about their sessions (``nekopower.outside.talk``): none is left behind."""

from __future__ import annotations

import asyncio
import os
import sys
import time

import psutil
import pytest

from nekopower.outside import talk
from nekopower.outside.talk import Talks, served
from nekopower.outside.types import Listed, OutsideRefused, Place
from nekopower.outside.ways.codex import CodexWay

# Writes down who it is, says nothing to whoever asks, and stays.
MUTE = "import os, sys, time\nopen(os.environ['PIDS'], 'a').write(f'{os.getpid()}\\n')\nprint('token=abcdefghijklmnopqrstuvwxyz0123', flush=True)\ntime.sleep(60)\n"


@pytest.fixture
def mute(tmp_path):
    script, pids = tmp_path / "mute.py", tmp_path / "pids"
    script.write_text(MUTE, encoding="utf-8")
    pids.touch()

    def up() -> list[int]:
        return [pid for pid in map(int, pids.read_text(encoding="utf-8").split()) if psutil.pid_exists(pid)]

    yield Place("codex", "own", (sys.executable, str(script)), {**os.environ, "PIDS": str(pids)}), pids, up
    for pid in up():
        psutil.Process(pid).kill()


async def gone(up) -> bool:
    until = time.monotonic() + 10
    while up() and time.monotonic() < until:
        await asyncio.sleep(0.05)
    return not up()


async def test_one_that_does_not_answer_as_it_is_greeted_is_ended(mute, monkeypatch):
    place, pids, up = mute
    asked = talk.RpcTalk.ask

    async def soon(self, method, params, *, timeout=60.0, missing="gone"):
        return await asked(self, method, params, timeout=1.0, missing=missing)

    monkeypatch.setattr(talk.RpcTalk, "ask", soon)
    talks = Talks()
    with pytest.raises(OutsideRefused):
        await CodexWay(talks).stamp(place, Listed("x"))
    assert pids.read_text(encoding="utf-8") and await gone(up)
    await talks.close()


async def test_a_service_that_does_not_come_up_is_ended_and_what_it_said_hides_its_password(mute):
    place, _pids, up = mute
    with pytest.raises(OutsideRefused) as refused:
        await served(place, (), ready=lambda _line: None, seconds=2.0)
    # Gone as this is back, and not a while after: a dead one that nobody collected counts as there (POSIX).
    assert up() == []
    assert refused.value.code == "timeout" and "abcdefgh" not in refused.value.detail
    assert await gone(up)


async def test_one_that_comes_up_as_the_host_shuts_down_is_ended():
    talks = Talks()
    ended = []

    class Late:
        alive = True

        async def end(self) -> None:
            ended.append(True)

    async def begin() -> Late:
        await talks.close()
        return Late()

    with pytest.raises(OutsideRefused):
        async with talks.talk(Place("codex", "own", ("x",), {}), "late", begin):
            raise AssertionError("it was handed out")
    assert ended == [True]


class _One:
    """A talk whose end takes as long as a test says."""

    alive = True

    def __init__(self) -> None:
        self.ending, self.may_end, self.over = asyncio.Event(), asyncio.Event(), False

    async def end(self) -> None:
        self.ending.set()
        await self.may_end.wait()
        self.over = True


PLACE = Place("codex", "own", ("x",), {})


async def test_an_account_is_let_go_of_only_once_what_is_being_started_for_it_is_ended():
    talks, one, starting, started = Talks(), _One(), asyncio.Event(), asyncio.Event()
    one.may_end.set()

    async def begin() -> _One:
        starting.set()
        await started.wait()
        return one

    async def ask() -> None:
        async with talks.talk(PLACE, "a", begin):
            await asyncio.sleep(0)

    asks = asyncio.ensure_future(ask())
    await starting.wait()
    letting = asyncio.ensure_future(talks.let_go("codex", "own"))
    await asyncio.sleep(0.05)
    assert not letting.done()
    started.set()
    await asyncio.wait_for(letting, 5)
    await asks
    assert one.over and not talks._up
    await talks.close()


async def test_a_command_is_waited_for_as_well_and_nothing_begins_while_folders_change_hands(monkeypatch):
    import threading

    running, may_end = threading.Event(), threading.Event()

    def run(*_args):
        running.set()
        assert may_end.wait(20)
        return 0, b"said", b""

    monkeypatch.setattr(talk, "_run", run)
    talks = Talks()
    first = asyncio.ensure_future(talks.run(PLACE, ()))
    await asyncio.to_thread(running.wait, 20)
    async with talks.held_back("codex"):
        letting = asyncio.ensure_future(talks.let_go("codex", "own"))
        await asyncio.sleep(0.05)
        assert not letting.done()
        may_end.set()
        await asyncio.wait_for(letting, 5)
        running.clear()

        async def begin() -> _One:
            begun.append(True)
            one.may_end.set()
            return one

        async def ask() -> None:
            async with talks.talk(PLACE, "a", begin):
                pass

        begun, one = [], _One()
        waiting = [asyncio.ensure_future(talks.run(PLACE, ())), asyncio.ensure_future(ask())]
        await asyncio.sleep(0.05)
        assert not running.is_set() and not begun and not any(task.done() for task in waiting)
    assert await first == "said" and (await asyncio.wait_for(asyncio.gather(*waiting), 5))[0] == "said" and begun
    await talks.close()


async def test_an_account_is_let_go_of_only_once_one_that_was_about_to_end_by_itself_did():
    talks, one, other = Talks(kept=0.0), _One(), _One()

    async def ask(place: Place, held: _One) -> None:
        async def begin() -> _One:
            return held

        async with talks.talk(place, "a", begin):
            pass

    await ask(PLACE, one)
    await asyncio.wait_for(one.ending.wait(), 5)
    assert not talks._up
    letting = asyncio.ensure_future(talks.let_go("codex", "own"))
    await asyncio.sleep(0.05)
    assert not letting.done()
    one.may_end.set()
    await asyncio.wait_for(letting, 5)
    assert one.over
    # Another account's is none of its business.
    await ask(Place("codex", "two", ("x",), {}), other)
    await asyncio.wait_for(other.ending.wait(), 5)
    await asyncio.wait_for(talks.let_go("codex", "own"), 5)
    assert not other.over
    other.may_end.set()
    await talks.close()


async def test_closing_waits_for_one_that_was_about_to_end_by_itself():
    talks, one = Talks(kept=0.0), _One()

    async def begin() -> _One:
        return one

    async with talks.talk(PLACE, "a", begin):
        pass
    await asyncio.wait_for(one.ending.wait(), 5)
    closing = asyncio.ensure_future(talks.close())
    await asyncio.sleep(0.05)
    assert not closing.done() and not one.over
    one.may_end.set()
    await asyncio.wait_for(closing, 5)
    assert one.over


@pytest.mark.parametrize("answer", [{}, {"sessions": None}, [], None])
async def test_an_answer_that_is_no_list_is_not_taken_for_an_empty_one(monkeypatch, answer):
    async def ask(_self, _method, _params, **_more):
        return answer

    monkeypatch.setattr(talk.RpcTalk, "ask", ask)
    with pytest.raises(OutsideRefused):
        [item async for item in talk.AcpTalk().sessions()]
    answer = {"sessions": []}
    assert [item async for item in talk.AcpTalk().sessions()] == []
