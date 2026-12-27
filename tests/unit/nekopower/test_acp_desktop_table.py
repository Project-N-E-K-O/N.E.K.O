"""Whatever becomes of the program a desktop app has, every part of the host goes by the same one of the programs there are.

A table: what can happen to it, by each use the host has for "where is the program" (design ``02``, section 9.4). The
real code over a made up file system; the user's own program is a script that says its version, and no agent is started.
"""

from __future__ import annotations

import os
import time
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp import desktop as desktop_module
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.provider import AcpKindDriver
from nekopower.host.outside import OWN, OutsideSessions
from nekopower.outside.talk import Talks
from tests.fake_clock import patch_module_clock
from tests.unit.nekopower.test_acp_catalog import _program
from tests.unit.nekopower.test_acp_desktop import App, _with
from tests.unit.nekopower.test_acp_install import Maker, _idle, _in_use

GONE, OLD = "runtime_desktop_gone", "runtime_too_old"


class Computer:
    """One with the desktop app, the adapter the host installed for it, and a host that has used it already."""

    def __init__(self, root: Path, now: list[float]) -> None:
        self.app, self.maker, self.root, self.now = App(root / "apps"), Maker(), root, now
        self.first = self.app.brings("1.7.0")
        self.start()

    def start(self) -> None:
        """The host starts: it knows nothing but what is on the disk."""
        app = App(self.app.root)
        app.says = self.app.says
        self.driver = AcpKindDriver(self.app.kind, search=[str(self.root / "bin")], programs=_with(self.maker, self.root / "agents", app))
        self.talks = Talks()
        way = types.SimpleNamespace(home_variable="", home_folder="", alone=lambda _home: False)
        ledger = types.SimpleNamespace(subscribe=lambda _told: lambda: None, _clock=time.time)
        self.outside = OutsideSessions(
            ledger, {self.app.kind.id: self.driver}, state_dir=lambda: self.root, projects=dict, talks=self.talks, ways=lambda *_kind: way,
        )

    def has_their_own(self) -> None:
        _program(self.root / "bin", "nowhere-adapter", "nowhere-adapter 2.0.0")
        _program(self.root / "bin", "nowhere-program", "1.6.0")

    def loses_it(self) -> None:
        self.app.drops(self.first)

    async def talk(self) -> str:
        """Which program a talk with the kind about the sessions elsewhere is with."""
        place = await self.outside._place(self.app.kind.id, OWN)

        async def begin() -> Any:
            async def end() -> None: ...

            return types.SimpleNamespace(alive=True, end=end, begun=(place.command, place.environment.get("PROGRAM_PATH")))

        async with self.talks.talk(place, "acp", begin) as held:
            return self.named(*held.begun)

    def named(self, command: tuple[str, ...], program: str | None) -> str:
        """What a program is called in the table: where it lies."""
        for name, where in (("whole", self.root / "agents"), ("theirs", self.root / "bin")):
            if program and Path(program).is_relative_to(where):
                return name
        return program if program and command else "?"


def _updated(on: Computer) -> str:
    on.loses_it()
    return on.app.brings("1.8.0")


def _beside(on: Computer) -> tuple[str, ...]:
    return on.first, on.app.brings("1.8.0")


def _removed(on: Computer) -> str:
    on.loses_it()
    return GONE


def _older(on: Computer) -> str:
    on.loses_it()
    on.app.brings("1.2.0")
    return OLD


def _silent(on: Computer) -> str:
    on.loses_it()
    on.app.brings("1.8.0", says="")
    return GONE


def _with_theirs(event: Callable[[Computer], Any]) -> Callable[[Computer], str]:
    def happens(on: Computer) -> str:
        event(on)
        return "theirs"

    return happens


async def _back(on: Computer) -> str:
    on.loses_it()
    # Seen while it was gone, by a page and by whoever gives work.
    assert (await on.driver.status())["managed"] is on.driver.fitness()["managed"] is False
    on.driver.installed()
    return on.app.brings("1.9.0")


async def _readable(on: Computer) -> str:
    """The new one could not be asked at first: a virus scanner had it."""
    on.loses_it()
    path = on.app.brings("1.8.0", says="")
    on.driver.installed()
    on.app.says[path] = "1.8.0"
    on.now[0] += 6
    return path


async def _whole(on: Computer) -> str:
    await on.driver.install(_in_use)
    return "whole"


EVENTS: dict[str, tuple[Callable[[Computer], Any], bool]] = {
    "nothing": (lambda on: on.first, False), "updated": (_updated, False), "updated, both there": (_beside, False),
    "removed": (_removed, False), "too old": (_older, False), "cannot be asked": (_silent, False),
    "nothing, theirs too": (lambda on: on.first, True), "updated, theirs too": (_updated, True),
    "removed, theirs too": (_with_theirs(_removed), True), "too old, theirs too": (_with_theirs(_older), True),
    "cannot be asked, theirs too": (_with_theirs(_silent), True),
    "back": (_back, False), "back, theirs too": (_back, True), "can be asked again": (_readable, False), "installed whole": (_whole, False),
}


async def _measure(on: Computer, began_with: Any, expected: tuple[str, ...], restarted: bool) -> dict[str, tuple[Any, Any]]:
    """Each use, with what it goes by and what it is to go by."""
    driver, kind = on.driver, on.app.kind
    now = expected[0]
    usable = now not in (GONE, OLD)
    cells: dict[str, tuple[Any, Any]] = {}

    def by(name: str, ask: Callable[[], Any]) -> None:
        try:
            found = ask()
            said = on.named(tuple(getattr(found, "command", None) or found.argv), found.env.get("PROGRAM_PATH"))
        except AcpUnavailable as exc:
            said = exc.code
        cells[name] = (said, said if said in expected else now)

    # In the order they come in, on a page that is open while it happens: nothing looks anew for the others first.
    installed = driver.installed()
    cells["before work"] = (("yes" if installed else driver.unfit().code), "yes" if usable else now)
    if not restarted:
        other = driver.superseded(began_with)
        # (Where the one it runs is there still beside a newer, either will do.)
        cells["a process that runs"] = (other, other if len(expected) > 1 else usable and on.first not in expected)
    try:
        cells["sessions elsewhere"] = ((said := await on.talk()), said if said in expected else now)
    except Exception as exc:  # noqa: BLE001 - what it says is the cell
        cells["sessions elsewhere"] = (getattr(exc, "code", type(exc).__name__), ("too_old" if now == OLD else "not_installed") if not usable else now)
    by("signing in", driver.finder.found)
    fitness = driver.fitness()
    cells["the list"] = ((fitness["managed"], (fitness["problem"] or {}).get("code")), (usable and now != "theirs", None if usable else now))
    by("the next process", driver.launch)
    status = await driver.status()
    at = status["path"] or "nowhere"
    where = "whole" if now == "whole" else now
    cells["where it is"] = (
        "theirs" if Path(at).is_relative_to(on.root / "bin") else "whole" if Path(at).is_relative_to(on.root / "agents") else at,
        at if at in expected else where if usable else "nowhere",
    )
    state = driver.install_state()
    cells["to be removed"] = (state["adapter"], now != "whole")
    cells["an update"] = (state["update"], False)
    fits = [each for each in expected if Path(each).is_absolute()]
    cells["what is missing"] = (bool(state["desktop"] and state["desktop"]["fits"]), bool(fits) or now == "whole")

    # Begun anew, as by somebody who had not installed it: the small part, then the whole of it in its place, then nothing.
    before = {path for path in on.app.root.rglob("*") if path.is_file()}
    await driver._programs.uninstall(kind)
    asked = len(on.maker.asked)
    try:
        await driver.install(_idle, desktop=True)
        small: Any = driver.launch().env["PROGRAM_PATH"]
    except AcpUnavailable as exc:
        small = (exc.code, len(on.maker.asked) - asked)
    cells["installing the small part"] = (small, small if small in fits else (on.first if now == "whole" else fits[0]) if fits or now == "whole" else (GONE, 0))
    await driver.install(_idle)
    by("after the whole of it", driver.launch)
    cells["after the whole of it"] = (cells["after the whole of it"][0], "whole")
    await driver.uninstall(_idle)
    cells["removing"] = (before - {path for path in on.app.root.rglob("*") if path.is_file()}, set())
    return cells


@pytest.mark.parametrize("restarted", [False, True], ids=["goes on", "started again"])
@pytest.mark.parametrize("event", EVENTS)
async def test_every_part_of_the_host_goes_by_the_same_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str, restarted: bool,
) -> None:
    monkeypatch.setattr("nekopower.acp.catalog._node_fits", lambda *_how: None)
    now = [1000.0]
    patch_module_clock(monkeypatch, desktop_module, monotonic=lambda: now[0])
    on = Computer(tmp_path, now)
    happens, theirs = EVENTS[event]
    if theirs:
        on.has_their_own()
    await on.driver.install(_idle, desktop=True)
    # Everything has looked for it once, and remembers what it remembers.
    began_with = on.driver.launch()
    assert began_with.env["PROGRAM_PATH"] == await on.talk() == on.driver.finder.found().env["PROGRAM_PATH"] == on.first
    on.driver.fitness(), on.driver.install_state()

    expected = happens(on)
    if not isinstance(expected, (str, tuple)):
        expected = await expected
    if restarted:
        on.start()
    cells = await _measure(on, began_with, (expected,) if isinstance(expected, str) else expected, restarted)
    if into := os.environ.get("DESKTOP_TABLE"):
        with open(into, "a", encoding="utf-8") as table:
            for use, (said, wanted) in cells.items():
                table.write(f"{event}\t{'restart' if restarted else 'on'}\t{use}\t{'ok' if said == wanted else 'WRONG'}\t{said}\t{wanted}\n")
    assert {use: said for use, (said, wanted) in cells.items() if said != wanted} == {}
