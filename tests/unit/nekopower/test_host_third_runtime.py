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

"""A third runtime takes part in everything by being registered: nothing of the host names it or is changed for it.

``Third`` is a driver written here. It is added to the drivers the host is
built with, and is then chosen, followed, backed off, asked for by name,
removed and installed like the two that are shipped.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nekopower.acp.catalog import KINDS
from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH
from nekopower.runtime_drivers import RuntimeCapabilities
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import scripted_runtime, wait_status, wait_until
from tests.unit.nekopower.test_host_dsh_wiring import (
    Installation,
    _dispatch,
    _fallbacks,
    _host,
    _report,
    _waiting_llm,
    _working,
)


class Third:
    """The driver of a runtime the host has never heard of; it runs the scripted sessions the others run."""

    name = "third"
    capabilities = RuntimeCapabilities(redirect=False, ephemeral_ask=False, steer_mid_turn=False, images=False)

    def __init__(self, pick: Any) -> None:
        self._factory = scripted_runtime(pick)
        self.is_installed = True
        self.failure: Exception | None = None
        self.prepared = 0

    def create(self, on_event: Any, host: Any) -> Any:
        return self._factory(on_event, host)

    def installed(self) -> bool:
        return self.is_installed

    def unsupported_reason(self, model: Any) -> str | None:
        return None

    def retry_seconds(self) -> float:
        return 60.0

    def is_unavailable(self, error: Exception) -> bool:
        return isinstance(error, ConnectionError)

    def supports_device_schemas(self, runtime: Any, model: Any) -> bool:
        return False

    def opened(self, runtime: Any, session_id: str) -> bool:
        return session_id in runtime.core.session_ids

    def resumed(self, runtime: Any, session_id: str) -> bool:
        return True

    async def prepare(self, runtime: Any, model: Any) -> None:
        self.prepared += 1
        if self.failure is not None:
            raise self.failure

    def forget_session(self, session_dir: Path) -> bool:
        return False

    async def status(self) -> dict[str, Any]:
        return {"version": "1"}

    async def install(self, stop: Any, on_progress: Any = None, *, desktop: bool = False) -> None:
        async def work() -> None:
            self.is_installed = True

        assert await stop(work)

    async def uninstall(self, stop: Any, *, purge: bool = False) -> None:
        async def work() -> None:
            self.is_installed = False

        if not await stop(work):
            raise ConnectionError("a session is in it")


@pytest.fixture
async def with_a_third(tmp_path, monkeypatch) -> Any:
    from nekopower import runtime_drivers

    shipped = runtime_drivers.shipped_drivers
    hosts: list[Any] = []

    def host_with(llm: Any) -> tuple[Any, Third]:
        pick = llm if callable(llm) else (lambda spec: llm)
        third = Third(pick)
        monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), third))
        return _host(hosts, tmp_path, pick, Installation(), default=RUNTIME_BUILTIN), third

    yield host_with
    for host in hosts:
        await host.shutdown()


async def _at_rest(host: Any) -> None:
    await wait_until(lambda: not host.task_agents.running, what="the session being released")


def _listed(runtimes: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The row of one runtime, by its name: its place changes with what else is registered."""
    (row,) = [item for item in runtimes if item["name"] == name]
    return row


async def test_a_third_runtime_takes_work_by_every_way_there_is(with_a_third):
    llm = ScriptedLLM([_report("failed", "one"), _report("ready", "two"), _report("ready", "three")])
    host, _third = with_a_third(llm)
    listed = (await host.runtimes())["runtimes"]
    assert [item["name"] for item in listed] == [RUNTIME_BUILTIN, RUNTIME_DSH, *KINDS, "third"]
    third = _listed(listed, "third")
    assert third["installed"] is True and third["capabilities"]["steer_mid_turn"] is False

    # Asked for by name, and gone on with where it began.
    made = await host.open_session("Lan", "Shop site", runtime="third")
    first = await _dispatch(host, "fix the header of the shop site")
    failed = await wait_status(host, first, "failed")
    await _at_rest(host)
    assert (failed.runtime, failed.session_id) == ("third", made["session_id"])
    assert await host.tell(first, "it is in web/")
    assert (await wait_status(host, first, "done")).runtime == "third"

    # By default.
    await host.set_default_runtime("third")
    assert (await wait_status(host, await _dispatch(host, "back up the notes"), "done")).runtime == "third"
    assert host.fake.dsh == [] and host.fake.builtin.created == []


async def test_a_session_that_ran_in_a_third_runtime_stays_there_when_new_work_goes_elsewhere(with_a_third):
    llm = ScriptedLLM([_report("failed", "the folder is missing"), _report("ready", "found it")])
    host, _third = with_a_third(llm)
    await host.set_default_runtime("third")
    commission_id = await _dispatch(host, "sort the photos")
    assert (await wait_status(host, commission_id, "failed")).runtime == "third"
    await _at_rest(host)

    # Nobody asked for it by name, so only what was said there holds it.
    await host.set_default_runtime(RUNTIME_BUILTIN)
    assert await host.tell(commission_id, "it is on drive D")
    assert (await wait_status(host, commission_id, "done")).runtime == "third"
    assert host.fake.builtin.created == []
    # Gone on with where it was, and not begun anew: it is told what was said, and not once more what it is.
    last = llm.requests[-1][-1]
    assert "it is on drive D" in str(last) and "sort the photos" not in str(last)


async def test_a_task_agent_follows_its_starter_into_a_third_runtime_and_out_of_it_by_name(with_a_third):
    lead, release = _waiting_llm()
    child = ScriptedLLM([_report("ready", "looked"), _report("ready", "looked again")])
    host, third = with_a_third(lambda spec: lead if spec.top_level else child)
    await host.set_default_runtime("third")
    commission_id = await _working(host)
    assert (await host.ledger.get(commission_id)).runtime == "third"

    await host.task_agents._cb_subagent_start(commission_id, {"description": "look", "prompt": "Look."})
    (follows,) = await host.ledger.select(parent_id=commission_id)
    assert (await wait_status(host, follows.id, "done")).runtime == "third"
    await host.task_agents._cb_subagent_start(
        commission_id, {"description": "look", "prompt": "Look.", "runtime": RUNTIME_DSH}
    )
    (elsewhere,) = [item for item in await host.ledger.select(parent_id=commission_id) if item.id != follows.id]
    assert (await wait_status(host, elsewhere.id, "done")).runtime == RUNTIME_DSH

    # What it can do is what is asked of it: not redirected, and answered no question beside its session.
    assert not await host.redirect(commission_id, "the other way")
    with pytest.raises(RuntimeError, match="answers no side question"):
        await host.ask_ephemeral(commission_id, "how far?")
    # In use, it is not removed.
    with pytest.raises(ConnectionError) as refused:
        await host.uninstall_runtime("third")
    assert host.runtime_refused("third", refused.value) and third.is_installed
    release.set()
    await wait_status(host, commission_id, "done")


@pytest.mark.parametrize("asked", [False, True])
async def test_a_refusal_that_is_heard_before_the_start_returns_is_a_refusal_all_the_same(with_a_third, monkeypatch, asked):
    """A runtime may take its time in ``start`` after it said that it opens no session."""
    from nekopower.runtime import protocol
    from nekopower.runtime.core import InProcessRuntime

    host, third = with_a_third(ScriptedLLM([_report("ready", "done")]))
    started = InProcessRuntime.start

    async def refuses(runtime: Any, spec: Any) -> None:
        if runtime is not host.task_agents.runtime_instance("third"):
            await started(runtime, spec)
            return
        host.task_agents._on_runtime_event(
            protocol.dump(protocol.ErrorEvent(session_id=spec.session_id, command="start", message="no such directory"))
        )
        await host.task_agents._caught_up()

    monkeypatch.setattr(InProcessRuntime, "start", refuses)
    if asked:
        await host.open_session("Lan", "Shop site", runtime="third")
    else:
        await host.set_default_runtime("third")
    commission_id = await _dispatch(host, "fix the header of the shop site")
    over = await wait_status(host, commission_id, "blocked" if asked else "done")
    if asked:
        assert "no such directory" in over.status_reason
        assert (await host.commission_detail(commission_id))["stuck_on_runtime"]["reason"] == "no such directory"
        assert await _fallbacks(host, commission_id) == []
    else:
        assert over.runtime == RUNTIME_BUILTIN
        assert await _fallbacks(host, commission_id) == [
            {"wanted": "third", "runtime": RUNTIME_BUILTIN, "reason": "no such directory"}
        ]


async def test_a_runtime_that_opens_nothing_and_does_not_say_why_is_left_alone_as_well(with_a_third, monkeypatch):
    from nekopower.host.task_agents import scheduling
    from nekopower.runtime.core import InProcessRuntime

    monkeypatch.setattr(scheduling, "_START_REFUSAL_WAIT_SECONDS", 0.05)
    host, third = with_a_third(ScriptedLLM([_report("ready", "done")]))
    started = InProcessRuntime.start

    async def says_nothing(runtime: Any, spec: Any) -> None:
        if runtime is not host.task_agents.runtime_instance("third"):
            await started(runtime, spec)

    monkeypatch.setattr(InProcessRuntime, "start", says_nothing)
    await host.open_session("Lan", "Shop site", runtime="third")
    stuck = await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "blocked")
    assert "it opened no session" in stuck.status_reason and third.prepared == 1
    # What does not ask for it by name is not made to try it at once.
    await host.set_default_runtime("third")
    done = await wait_status(host, await _dispatch(host, "back up the notes"), "done")
    assert done.runtime == RUNTIME_BUILTIN and third.prepared == 1
    assert "a moment ago: it opened no session" in (await _fallbacks(host, done.id))[0]["reason"]


async def test_a_refusal_that_is_heard_after_the_built_in_runtime_took_over_is_not_taken_for_its_own(with_a_third, monkeypatch):
    from nekopower.runtime import protocol
    from nekopower.runtime.core import InProcessRuntime

    llm, release = _waiting_llm()
    host, _third = with_a_third(llm)
    started = InProcessRuntime.start

    async def refuses(runtime: Any, spec: Any) -> None:
        # The third one says nothing yet, and opens nothing.
        if runtime is not host.task_agents.runtime_instance("third"):
            await started(runtime, spec)

    monkeypatch.setattr(InProcessRuntime, "start", refuses)
    await host.set_default_runtime("third")
    commission_id = await _working(host)
    await wait_until(lambda: bool(llm.requests), what="the built-in runtime being at work")
    session = host.task_agents._sessions[commission_id]
    assert session.runtime_name == RUNTIME_BUILTIN
    # Now it says why, with the commission at work elsewhere.
    host.task_agents._on_runtime_event(
        protocol.dump(protocol.ErrorEvent(session_id=session.session_id, command="start", message="no such directory"))
    )
    assert await _fallbacks(host, commission_id) == [
        {"wanted": "third", "runtime": RUNTIME_BUILTIN, "reason": "no such directory"}
    ]
    assert (await host.ledger.get(commission_id)).status == "working"
    release.set()
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN


async def test_a_session_at_work_in_a_third_runtime_is_copied_by_that_runtime(with_a_third, monkeypatch):
    """It has the last of what was said in hand, and writes it out first."""
    llm, release = _waiting_llm()
    host, _third = with_a_third(llm)
    await host.set_default_runtime("third")
    commission_id = await _working(host)
    await wait_until(lambda: bool(llm.requests), what="its first request")
    runtime = host.task_agents.runtime_instance("third")
    asked: list[str] = []
    fork = runtime.fork

    async def noted(session_id: str, **kwargs: Any) -> None:
        asked.append(kwargs["source_session_id"])
        await fork(session_id, **kwargs)

    monkeypatch.setattr(runtime, "fork", noted)
    source = (await host.ledger.get(commission_id)).session_id
    copy = await host.task_agents.fork_session(source)
    assert asked == [source] and copy.runtime == "third" and host.fake.builtin.created == []
    release.set()
    await wait_status(host, commission_id, "done")


async def test_the_console_passes_on_why_a_third_runtime_is_not_removed(with_a_third):
    import httpx2 as httpx
    from fastapi import FastAPI

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    llm, release = _waiting_llm()
    host, _third = with_a_third(llm)
    await host.set_default_runtime("third")
    commission_id = await _working(host)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: "token"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers={TOKEN_HEADER: "token"},
    ) as client:
        refused = await client.post("/console/runtimes/third/uninstall")
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "runtime_refused", "runtime": "third", "message": "a session is in it"}
    release.set()
    await wait_status(host, commission_id, "done")


async def test_a_third_runtime_that_fails_is_backed_off_alone_and_leaves_only_what_named_it_stuck(with_a_third):
    host, third = with_a_third(ScriptedLLM([_report("ready", str(number)) for number in range(5)]))
    await host.set_default_runtime("third")
    third.failure = ConnectionError("nobody is logged in")

    # By default: the built-in runtime has it, with the reason, and the next is not made to wait for it.
    first = await wait_status(host, await _dispatch(host, "sort the photos"), "done")
    second = await wait_status(host, await _dispatch(host, "back up the notes"), "done")
    assert (first.runtime, second.runtime, third.prepared) == (RUNTIME_BUILTIN, RUNTIME_BUILTIN, 1)
    assert await _fallbacks(host, first.id) == [
        {"wanted": "third", "runtime": RUNTIME_BUILTIN, "reason": "nobody is logged in"}
    ]
    assert "a moment ago" in (await _fallbacks(host, second.id))[0]["reason"]
    view = {item["name"]: item for item in (await host.runtimes())["runtimes"]}
    assert view["third"]["last_error"] == "nobody is logged in" and view[RUNTIME_DSH]["last_error"] is None
    # dsh is none the worse for it.
    await host.set_default_runtime(RUNTIME_DSH)
    assert (await wait_status(host, await _dispatch(host, "plan the trip"), "done")).runtime == RUNTIME_DSH

    # By name: stuck, and the user gives it to the built-in one.
    await host.open_session("Lan", "Shop site", runtime="third")
    commission_id = await _dispatch(host, "fix the header of the shop site")
    stuck = await wait_status(host, commission_id, "blocked")
    assert "nobody is logged in" in stuck.status_reason and third.prepared == 2
    await _at_rest(host)
    assert await host.give_to_builtin(commission_id)
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN
    await _at_rest(host)

    # Removed and put back, it starts with a clean slate.
    await host.uninstall_runtime("third")
    assert _listed((await host.runtimes())["runtimes"], "third")["installed"] is False
    third.failure = None
    status = await host.install_runtime("third")
    assert status["installed"] is True and status["last_error"] is None and status["installation"] == {"version": "1"}
    await host.set_default_runtime("third")
    assert (await wait_status(host, await _dispatch(host, "water the plants"), "done")).runtime == "third"


async def test_what_is_up_to_look_at_its_sessions_is_ended_before_it_is_removed(with_a_third):
    from nekopower.outside.types import Place

    host, third = with_a_third(ScriptedLLM([]))
    ended: list[tuple[str, bool]] = []

    class Up:
        alive = True

        def __init__(self, whose: str) -> None:
            self.whose = whose

        async def end(self) -> None:
            ended.append((self.whose, third.is_installed))

    async def looked(kind: str, account: str) -> None:
        async def begin() -> Up:
            return Up(f"{kind} {account}")

        async with host.outside._talks.talk(Place(kind, account, ("x",), {}), "acp", begin):
            pass

    for whose in (("third", "own"), ("third", "acc_1"), ("codex", "own")):
        await looked(*whose)
    # Those of every account of it, while it is there still; of no other kind.
    await host.uninstall_runtime("third")
    assert sorted(ended) == [("third acc_1", True), ("third own", True)] and not third.is_installed
    await looked("third", "own")


async def test_which_program_there_is_is_told_only_once_the_host_has_removed_its_own(with_a_third):
    from types import SimpleNamespace

    from nekopower.acp.catalog import Found

    host, _third = with_a_third(ScriptedLLM([]))
    there = [Found(command=("ours",), path="ours")]
    host.outside._drivers = {"opencode": SimpleNamespace(finder=SimpleNamespace(look=lambda: (there[0], None)))}
    async with host.outside.none_up("opencode"):
        asking = asyncio.ensure_future(host.outside._place("opencode", "own"))
        await asyncio.sleep(0.05)
        assert not asking.done()
        there[0] = Found(command=("the user's own",), path="theirs")
    assert (await asyncio.wait_for(asking, 5)).command == ("the user's own",)


async def test_a_runtime_its_sessions_cannot_be_handed_the_gateway_in_is_neither_handed_it_nor_told_of_it(tmp_path, monkeypatch):
    import dataclasses

    from config.prompts import prompts_nekopower_brain as brain
    from nekopower import runtime_drivers

    shipped = runtime_drivers.shipped_drivers
    specs: list[Any] = []
    llm = ScriptedLLM([_report("ready", "done")])

    def pick(spec: Any) -> Any:
        specs.append(spec)
        return llm

    third = Third(pick)
    third.capabilities = dataclasses.replace(Third.capabilities, gateway=False)
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), third))
    hosts: list[Any] = []
    host = _host(hosts, tmp_path, pick, Installation(), default=RUNTIME_BUILTIN)
    try:
        await host.open_session("Lan", "Shop site", runtime="third")
        done = await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "done")
        assert done.runtime == "third"
        (spec,) = specs
        # The host has a gateway (the built-in runtime's sessions are handed it: ``test_host_task_agents``).
        assert host.gateway is not None
        assert spec.gateway is None and brain.TASK_AGENT_BRIEF_GATEWAY_NOTE not in (spec.instructions or "")
    finally:
        for made in hosts:
            await made.shutdown()


async def test_the_built_in_runtime_that_takes_over_from_one_without_the_gateway_is_handed_it(tmp_path, monkeypatch):
    import dataclasses

    from config.prompts import prompts_nekopower_brain as brain
    from nekopower.dsh.provider import DshDriver

    # dsh as a runtime its sessions cannot be handed the gateway in, which refuses the session.
    monkeypatch.setattr(DshDriver, "capabilities", dataclasses.replace(DshDriver.capabilities, gateway=False))
    specs: list[Any] = []
    llm = ScriptedLLM([_report("ready", "sorted")])

    def pick(spec: Any) -> Any:
        specs.append(spec)
        return llm

    hosts: list[Any] = []
    host = _host(hosts, tmp_path, pick, Installation())
    try:
        host.fake.behaviour["refuses"] = "refused"
        done = await wait_status(host, await _dispatch(host, "sort the photos"), "done", "failed")
        assert (done.status, done.runtime) == ("done", RUNTIME_BUILTIN)
        (spec,) = specs
        # Opened anew for the built-in runtime: handed the gateway, and told of it.
        assert spec.gateway is not None and brain.TASK_AGENT_BRIEF_GATEWAY_NOTE in spec.instructions
    finally:
        for made in hosts:
            await made.shutdown()


async def test_work_in_a_runtime_on_the_users_own_account_is_not_counted_against_the_free_quota(tmp_path, monkeypatch):
    import dataclasses

    from nekopower import runtime_drivers
    from tests.unit.nekopower import test_host_dsh_wiring

    async def free_model() -> dict[str, Any]:
        # Task agents are given the built-in free key, whose requests the meter counts.
        return {"model": "fake-model", "api_key": "free-access", "base_url": "http://127.0.0.1:9/v1"}

    monkeypatch.setattr(test_host_dsh_wiring, "model_with_an_address", free_model)
    shipped = runtime_drivers.shipped_drivers
    llm = ScriptedLLM([_report("ready", "done")])
    third = Third(lambda spec: llm)
    third.capabilities = dataclasses.replace(Third.capabilities, model_route="own")
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), third))
    counted: list[str] = []

    async def meter(key: str) -> bool:
        # The free daily quota is used up.
        counted.append(key)
        return False

    hosts: list[Any] = []
    host = _host(hosts, tmp_path, lambda spec: llm, Installation(), default=RUNTIME_BUILTIN, task_agent_meter=meter)
    try:
        await host.open_session("Lan", "Shop site", runtime="third")
        done = await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "done", "failed")
        assert (done.status, done.runtime) == ("done", "third") and counted == []
        # Woken again later, once its session is no longer open: not counted ahead either,
        # also where it went there by default and not by name (it goes on where it was opened).
        kept = await host.ledger.get_session(done.session_id)
        assert await host.task_agents._goes_free(kept) is False
        assert await host.task_agents._goes_free(dataclasses.replace(kept, wanted_runtime="")) is False
    finally:
        for made in hosts:
            await made.shutdown()


async def test_the_built_in_runtime_that_takes_over_from_one_on_the_users_own_account_counts_the_free_quota(tmp_path, monkeypatch):
    import dataclasses

    from nekopower import runtime_drivers
    from nekopower.host.task_agents import scheduling
    from nekopower.runtime.core import InProcessRuntime
    from tests.unit.nekopower import test_host_dsh_wiring

    async def free_model() -> dict[str, Any]:
        return {"model": "fake-model", "api_key": "free-access", "base_url": "http://127.0.0.1:9/v1"}

    monkeypatch.setattr(test_host_dsh_wiring, "model_with_an_address", free_model)
    monkeypatch.setattr(scheduling, "_START_REFUSAL_WAIT_SECONDS", 0.05)
    shipped = runtime_drivers.shipped_drivers
    llm = ScriptedLLM([_report("ready", "done")])
    third = Third(lambda spec: llm)
    third.capabilities = dataclasses.replace(Third.capabilities, model_route="own")
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), third))
    counted: list[str] = []

    async def meter(key: str) -> bool:
        counted.append(key)
        return True

    hosts: list[Any] = []
    host = _host(hosts, tmp_path, lambda spec: llm, Installation(), default=RUNTIME_BUILTIN, task_agent_meter=meter)
    started = InProcessRuntime.start

    async def says_nothing(runtime: Any, spec: Any) -> None:
        if runtime is not host.task_agents.runtime_instance("third"):
            await started(runtime, spec)

    monkeypatch.setattr(InProcessRuntime, "start", says_nothing)
    try:
        # Not asked for by name: the third opens no session, and the built-in runtime takes the work over.
        await host.set_default_runtime("third")
        done = await wait_status(host, await _dispatch(host, "back up the notes"), "done", "failed", "blocked")
        assert done.runtime == RUNTIME_BUILTIN
        # It works with the free key, and is counted against the free daily quota as ever.
        assert counted
    finally:
        for made in hosts:
            await made.shutdown()

