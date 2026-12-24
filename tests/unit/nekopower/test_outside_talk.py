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
    assert (refused.value.code, refused.value.detail) == ("timeout", "token=…") or "abcdefgh" not in refused.value.detail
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
