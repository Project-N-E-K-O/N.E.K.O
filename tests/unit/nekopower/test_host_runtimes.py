"""Which runtime a commission's task agent runs in."""

from __future__ import annotations

from typing import Any

import pytest

from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH, RuntimeUnavailable, Runtimes
from nekopower.runtime.protocol import ModelConfig

MODEL = ModelConfig(model="m", base_url="http://127.0.0.1:9/v1", api_key="k")


class Installation:
    """What the choice reads of a dsh installation."""

    def __init__(self, *, installed: bool = True) -> None:
        self.is_installed = installed
        self.looked = 0

    def installed(self) -> bool:
        self.looked += 1
        return self.is_installed


class Dsh:
    """A dsh runtime that can be told not to come up."""

    def __init__(self) -> None:
        self.prepared: list[Any] = []
        self.failure: Exception | None = None
        # Set to hold ``prepare`` up until it is set.
        self.gate: Any = None
        self.shut_down = 0

    async def prepare(self, model: Any) -> None:
        self.prepared.append(model)
        if self.gate is not None:
            await self.gate.wait()
        if self.failure is not None:
            raise self.failure

    async def shutdown(self) -> None:
        self.shut_down += 1


class Chosen(Runtimes):
    """The registry, with where a session goes and the making ready of it asked for in one call, as a start does."""

    async def go(
        self, model: Any, *, begun_in: str | None = None, asked: str | None = None, parent_runtime: str | None = None
    ) -> tuple[str, Any, str | None]:
        where = await self.destination(begun_in=begun_in, asked=asked, parent_runtime=parent_runtime)
        return await self.choose(model, where)


def _runtimes(installation: Any = None, *, default: str = RUNTIME_DSH) -> tuple[Chosen, Dsh, list[str]]:
    made: list[str] = []
    dsh = Dsh()

    def builtin(on_event: Any, host: Any) -> Any:
        made.append(RUNTIME_BUILTIN)
        return object()

    def dsh_factory(on_event: Any, host: Any, installed: Any) -> Any:
        assert installed is installation
        made.append(RUNTIME_DSH)
        return dsh

    runtimes = Chosen(
        on_event=lambda event: None,
        callbacks=lambda: "the host's callbacks",
        builtin_factory=builtin,
        default=lambda: default,
        dsh=installation,
        dsh_factory=dsh_factory,
    )
    return runtimes, dsh, made


async def test_without_dsh_there_is_only_the_built_in_runtime() -> None:
    runtimes, _dsh, made = _runtimes(None)
    assert not runtimes.started

    name, runtime, note = await runtimes.go(MODEL)
    again = await runtimes.go(MODEL, begun_in=RUNTIME_DSH)

    assert (name, note) == (RUNTIME_BUILTIN, None) and runtimes.get(RUNTIME_BUILTIN) is runtime
    assert again[0] == RUNTIME_BUILTIN and again[1] is runtime
    # Created once, and nothing of dsh.
    assert made == [RUNTIME_BUILTIN] and runtimes.get(RUNTIME_DSH) is None and runtimes.started


async def test_a_new_commission_runs_in_dsh_when_new_work_goes_there_and_it_is_installed() -> None:
    runtimes, dsh, made = _runtimes(Installation())

    name, runtime, note = await runtimes.go(MODEL)

    assert (name, runtime, note) == (RUNTIME_DSH, dsh, None)
    # Made ready before the commission is given to it; the built-in runtime is not even created.
    assert dsh.prepared == [MODEL] and made == [RUNTIME_DSH]


@pytest.mark.parametrize(("installed", "default"), [(False, RUNTIME_DSH), (True, RUNTIME_BUILTIN), (True, "retired")])
async def test_a_new_commission_runs_in_the_built_in_runtime_otherwise(installed: bool, default: str) -> None:
    runtimes, dsh, made = _runtimes(Installation(installed=installed), default=default)
    name, _runtime, note = await runtimes.go(MODEL)
    assert (name, note) == (RUNTIME_BUILTIN, None) and dsh.prepared == [] and made == [RUNTIME_BUILTIN]


async def test_a_commission_goes_back_to_the_runtime_it_began_in() -> None:
    # Began in the built-in runtime, and dsh was installed since: it stays.
    runtimes, dsh, _made = _runtimes(Installation())
    assert (await runtimes.go(MODEL, begun_in=RUNTIME_BUILTIN))[0] == RUNTIME_BUILTIN
    assert dsh.prepared == []

    # Began in dsh, and the user has new work go elsewhere since: it stays, too.
    runtimes, dsh, _made = _runtimes(Installation(), default=RUNTIME_BUILTIN)
    assert (await runtimes.go(MODEL, begun_in=RUNTIME_DSH))[0] == RUNTIME_DSH
    assert (await runtimes.go(MODEL))[0] == RUNTIME_BUILTIN


async def test_a_commission_that_began_in_a_dsh_that_is_gone_starts_over_in_the_built_in_runtime() -> None:
    runtimes, dsh, _made = _runtimes(Installation(installed=False))
    name, _runtime, note = await runtimes.go(MODEL, begun_in=RUNTIME_DSH)
    assert name == RUNTIME_BUILTIN and note == "dsh is no longer installed" and dsh.prepared == []


async def test_a_task_agent_started_by_another_runs_where_that_one_runs() -> None:
    runtimes, dsh, _made = _runtimes(Installation(), default=RUNTIME_BUILTIN)
    assert (await runtimes.go(MODEL, parent_runtime=RUNTIME_DSH))[0] == RUNTIME_DSH

    runtimes, dsh, _made = _runtimes(Installation())
    assert (await runtimes.go(MODEL, parent_runtime=RUNTIME_BUILTIN))[0] == RUNTIME_BUILTIN
    assert dsh.prepared == []

    runtimes, _dsh, _made = _runtimes(Installation(installed=False))
    assert (await runtimes.go(MODEL, parent_runtime=RUNTIME_DSH))[0] == RUNTIME_BUILTIN


async def test_a_dsh_that_cannot_be_made_ready_leaves_the_commission_to_the_built_in_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from config import nekopower_settings
    from nekopower.dsh import DshUnavailable

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = DshUnavailable("dsh did not load the permission guard")

    name, runtime, note = await runtimes.go(MODEL)

    assert name == RUNTIME_BUILTIN and runtime is runtimes.get(RUNTIME_BUILTIN)
    assert note == "dsh did not load the permission guard" == runtimes.last_error_of(RUNTIME_DSH)
    # The next new commission does not wait for dsh to fail again...
    dsh.failure = None
    name, _runtime, note = await runtimes.go(MODEL)
    assert name == RUNTIME_BUILTIN and "a moment ago" in str(note) and len(dsh.prepared) == 1
    # ...but one that began in dsh is tried there all the same: only dsh has what was said in it.
    assert (await runtimes.go(MODEL, begun_in=RUNTIME_DSH))[0] == RUNTIME_DSH
    assert runtimes.last_error_of(RUNTIME_DSH) is None
    # And once dsh worked, new commissions go to it again.
    assert (await runtimes.go(MODEL))[0] == RUNTIME_DSH

    dsh.failure = DshUnavailable("dsh could not be started")
    assert (await runtimes.go(MODEL))[0] == RUNTIME_BUILTIN
    monkeypatch.setattr(nekopower_settings, "DSH_RETRY_SECONDS", 0.0)
    dsh.failure = None
    # After a while it is tried again.
    assert (await runtimes.go(MODEL))[0] == RUNTIME_DSH


async def test_a_commission_that_began_in_dsh_and_cannot_go_back_is_told_why() -> None:
    from nekopower.dsh import DshUnavailable

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = DshUnavailable("dsh could not be started: no such file")
    name, _runtime, note = await runtimes.go(MODEL, begun_in=RUNTIME_DSH)
    assert name == RUNTIME_BUILTIN and note == "dsh could not be started: no such file"


async def test_a_model_dsh_is_not_served_on_is_no_failure_of_dsh() -> None:
    runtimes, dsh, _made = _runtimes(Installation())
    anthropic = ModelConfig(model="claude", base_url="https://example.invalid", api_key="k", provider_type="anthropic")

    name, _runtime, note = await runtimes.go(anthropic)

    assert name == RUNTIME_BUILTIN and "Anthropic" in str(note)
    # dsh was not started for it, and the next commission with another model is not kept from it.
    assert dsh.prepared == [] and runtimes.last_error_of(RUNTIME_DSH) is None
    assert (await runtimes.go(MODEL))[0] == RUNTIME_DSH


async def test_a_dsh_that_was_ready_and_opened_no_session_is_left_alone_for_a_while() -> None:
    runtimes, dsh, _made = _runtimes(Installation())
    assert (await runtimes.go(MODEL))[0] == RUNTIME_DSH

    runtimes.refused(RUNTIME_DSH, "dsh refused the session: no such directory")

    name, _runtime, note = await runtimes.go(MODEL)
    assert name == RUNTIME_BUILTIN and "dsh refused the session: no such directory" in str(note)
    assert runtimes.last_error_of(RUNTIME_DSH) == "dsh refused the session: no such directory" and len(dsh.prepared) == 1


async def test_dsh_is_ended_unless_a_session_is_in_it_and_made_anew_when_next_needed() -> None:
    runtimes, dsh, made = _runtimes(Installation())
    await runtimes.go(MODEL)
    await runtimes.go(MODEL, begun_in=RUNTIME_BUILTIN)

    assert await runtimes.retire(RUNTIME_DSH, lambda: True) is False
    assert dsh.shut_down == 0 and runtimes.get(RUNTIME_DSH) is dsh

    assert await runtimes.retire(RUNTIME_DSH, lambda: False) is True
    assert dsh.shut_down == 1 and [name for name, _runtime in runtimes.created()] == [RUNTIME_BUILTIN]
    # With nothing to end, it is ended.
    assert await runtimes.retire(RUNTIME_DSH, lambda: False) is True and dsh.shut_down == 1
    await runtimes.go(MODEL)
    assert made == [RUNTIME_DSH, RUNTIME_BUILTIN, RUNTIME_DSH]


async def test_ending_dsh_waits_for_a_commission_that_is_being_given_it() -> None:
    import asyncio

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.gate = asyncio.Event()
    choosing = asyncio.ensure_future(runtimes.go(MODEL))
    await asyncio.sleep(0.05)

    # Whether a session is in dsh is asked once that commission has its runtime.
    retiring = asyncio.ensure_future(runtimes.retire(RUNTIME_DSH, lambda: choosing.done()))
    await asyncio.sleep(0.05)
    assert not retiring.done() and dsh.shut_down == 0
    dsh.gate.set()

    assert (await choosing)[0] == RUNTIME_DSH
    assert await retiring is False and dsh.shut_down == 0 and runtimes.get(RUNTIME_DSH) is dsh


async def test_no_commission_starts_dsh_while_its_program_is_being_removed() -> None:
    import asyncio

    installation = Installation()
    runtimes, dsh, _made = _runtimes(installation)
    assert (await runtimes.go(MODEL))[0] == RUNTIME_DSH
    removing = asyncio.Event()
    removed = asyncio.Event()

    async def remove() -> None:
        removing.set()
        await removed.wait()
        installation.is_installed = False

    retiring = asyncio.ensure_future(runtimes.retire(RUNTIME_DSH, lambda: False, remove))
    await asyncio.wait_for(removing.wait(), 1)
    # A commission that wants dsh meanwhile waits: its program is going.
    choosing = asyncio.ensure_future(runtimes.go(MODEL))
    await asyncio.sleep(0.05)
    assert not choosing.done() and len(dsh.prepared) == 1

    removed.set()
    assert await retiring is True and dsh.shut_down == 1
    name, _runtime, note = await choosing

    # dsh is gone, which is no failure of dsh: nothing is noted against it.
    assert (name, note) == (RUNTIME_BUILTIN, None) and len(dsh.prepared) == 1 and runtimes.last_error_of(RUNTIME_DSH) is None
    # One that began in dsh is told why it starts over.
    assert (await runtimes.go(MODEL, begun_in=RUNTIME_DSH))[2] == "dsh is no longer installed"


async def test_a_commission_for_the_built_in_runtime_does_not_wait_for_dsh() -> None:
    import asyncio

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.gate = asyncio.Event()
    slow = asyncio.ensure_future(runtimes.go(MODEL))
    await asyncio.sleep(0.05)

    # dsh takes its time to come up, or to turn out not to: these three go to the built-in runtime meanwhile.
    stays = await asyncio.wait_for(runtimes.go(MODEL, begun_in=RUNTIME_BUILTIN), 1)
    child = await asyncio.wait_for(runtimes.go(MODEL, parent_runtime=RUNTIME_BUILTIN), 1)
    anthropic = ModelConfig(model="claude", base_url="https://example.invalid", api_key="k", provider_type="anthropic")
    unserved = await asyncio.wait_for(runtimes.go(anthropic), 1)
    assert [chosen[0] for chosen in (stays, child, unserved)] == [RUNTIME_BUILTIN] * 3 and not slow.done()

    # One that is to run in dsh waits its turn, and does not try a dsh that just failed.
    waiting = asyncio.ensure_future(runtimes.go(MODEL))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    from nekopower.dsh import DshUnavailable

    dsh.failure = DshUnavailable("dsh could not be started")
    dsh.gate.set()
    assert (await slow)[0] == RUNTIME_BUILTIN
    name, _runtime, note = await waiting
    assert name == RUNTIME_BUILTIN and "a moment ago" in str(note) and len(dsh.prepared) == 1


async def test_whatever_keeps_dsh_from_working_the_commission_is_still_done() -> None:
    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = RuntimeError("a bug")
    name, runtime, note = await runtimes.go(MODEL)
    assert name == RUNTIME_BUILTIN and runtime is runtimes.get(RUNTIME_BUILTIN)
    assert note == "dsh failed: RuntimeError: a bug" == runtimes.last_error_of(RUNTIME_DSH)


async def test_a_choice_that_is_cancelled_is_cancelled() -> None:
    import asyncio

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await runtimes.go(MODEL)
    assert runtimes.last_error_of(RUNTIME_DSH) is None


async def test_the_runtimes_are_handed_over_for_shutting_down_and_made_anew_afterwards() -> None:
    runtimes, dsh, made = _runtimes(Installation())
    await runtimes.go(MODEL)
    await runtimes.go(MODEL, begun_in=RUNTIME_BUILTIN)

    taken = runtimes.take_all()

    assert [name for name, _runtime in taken] == [RUNTIME_DSH, RUNTIME_BUILTIN] and not runtimes.started
    await runtimes.go(MODEL)
    assert made == [RUNTIME_DSH, RUNTIME_BUILTIN, RUNTIME_DSH] and [name for name, _ in runtimes.created()] == [RUNTIME_DSH]


# ---------------------------------------------------------------------------
# What settles where a session goes
# ---------------------------------------------------------------------------


async def test_where_a_session_goes_is_settled_by_the_first_of_four_that_says_so() -> None:
    runtimes, _dsh, _made = _runtimes(Installation(), default="by-default")

    async def where(**said: str | None) -> tuple[str, str]:
        found = await runtimes.destination(**said)
        return found.name, found.by

    everything = {"begun_in": "holds-it", "asked": "named", "parent_runtime": "starters"}
    assert await where(**everything) == ("holds-it", "owner")
    assert await where(**{**everything, "begun_in": None}) == ("named", "asked")
    assert await where(parent_runtime="starters") == ("starters", "parent")
    assert await where() == ("by-default", "default")
    # An empty name is none.
    assert await where(asked="", parent_runtime="") == ("by-default", "default")


async def test_a_default_that_cannot_be_read_is_the_built_in_runtime() -> None:
    def unreadable() -> str:
        raise OSError("the settings are gone")

    runtimes = Runtimes(on_event=print, callbacks=dict, builtin_factory=lambda *_: object(), default=unreadable)
    assert (await runtimes.destination()).name == RUNTIME_BUILTIN
    assert (await Runtimes(on_event=print, callbacks=dict, builtin_factory=lambda *_: object()).destination()).name == (
        RUNTIME_BUILTIN
    )


@pytest.mark.parametrize(
    ("by", "gone", "fails"),
    [
        # Nobody meant dsh for it: another runtime is as good, and a runtime that is not there is no news.
        ({"parent_runtime": RUNTIME_DSH}, None, "dsh did not come up"),
        ({}, None, "dsh did not come up"),
        # What was said in it is lost, which is told.
        ({"begun_in": RUNTIME_DSH}, "dsh is no longer installed", "dsh did not come up"),
    ],
)
async def test_what_was_not_asked_for_by_name_is_left_to_the_built_in_runtime(
    by: dict[str, str], gone: str | None, fails: str
) -> None:
    from nekopower.dsh import DshUnavailable

    runtimes, _dsh, _made = _runtimes(Installation(installed=False))
    assert (await runtimes.go(MODEL, **by))[::2] == (RUNTIME_BUILTIN, gone)

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = DshUnavailable("dsh did not come up")
    assert (await runtimes.go(MODEL, **by))[::2] == (RUNTIME_BUILTIN, fails)


async def test_a_runtime_that_was_asked_for_by_name_is_not_replaced() -> None:
    from nekopower.dsh import DshUnavailable

    runtimes, dsh, made = _runtimes(Installation(installed=False), default=RUNTIME_BUILTIN)
    with pytest.raises(RuntimeUnavailable, match="dsh is not installed") as refused:
        await runtimes.go(MODEL, asked=RUNTIME_DSH)
    assert (refused.value.runtime, refused.value.reason) == (RUNTIME_DSH, "dsh is not installed")
    with pytest.raises(RuntimeUnavailable, match="codex is not installed"):
        await runtimes.go(MODEL, asked="codex")
    # Not even the built-in runtime was created for it.
    assert made == []

    runtimes, dsh, made = _runtimes(Installation(), default=RUNTIME_BUILTIN)
    anthropic = ModelConfig(model="claude", base_url="https://example.invalid", api_key="k", provider_type="anthropic")
    with pytest.raises(RuntimeUnavailable, match="Anthropic"):
        await runtimes.go(anthropic, asked=RUNTIME_DSH)
    dsh.failure = DshUnavailable("dsh did not come up")
    for _ in range(2):
        # Asked for, it is tried again at once: whoever asks is told how it stands now.
        with pytest.raises(RuntimeUnavailable, match="it was to run in dsh, which cannot take it: dsh did not come up"):
            await runtimes.go(MODEL, asked=RUNTIME_DSH)
    assert len(dsh.prepared) == 2 and RUNTIME_BUILTIN not in made
    dsh.failure = None
    assert (await runtimes.go(MODEL, asked=RUNTIME_DSH))[1] is dsh
    # The built-in one can be asked for as well, over whatever new work goes to.
    runtimes, dsh, _made = _runtimes(Installation(), default=RUNTIME_DSH)
    assert (await runtimes.go(MODEL, asked=RUNTIME_BUILTIN))[0] == RUNTIME_BUILTIN and dsh.prepared == []


async def test_what_another_program_failed_on_is_forgotten_with_that_program() -> None:
    from nekopower.dsh import DshUnavailable

    runtimes, dsh, _made = _runtimes(Installation())
    dsh.failure = DshUnavailable("a broken download")
    assert (await runtimes.go(MODEL))[0] == RUNTIME_BUILTIN
    dsh.failure = None

    async def replaced() -> None:
        assert runtimes.last_error_of(RUNTIME_DSH) == "a broken download"

    # Ending it alone (a restart, say) clears nothing; putting another program in its place does.
    assert await runtimes.retire(RUNTIME_DSH, lambda: False)
    assert (await runtimes.go(MODEL))[0] == RUNTIME_BUILTIN
    assert await runtimes.retire(RUNTIME_DSH, lambda: False, replaced)
    assert runtimes.last_error_of(RUNTIME_DSH) is None and (await runtimes.go(MODEL))[0] == RUNTIME_DSH
    with pytest.raises(KeyError):
        await runtimes.retire("codex", lambda: False)
