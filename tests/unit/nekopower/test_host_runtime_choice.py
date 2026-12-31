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

"""A session asked to run in one runtime by name: how that is said, and what becomes of it when the runtime cannot.

The runtimes are the scripted stand-ins of ``test_host_dsh_wiring.py``; only the
task agent started in dsh by its name runs in the real driver, against
``fake_dsh.py``. A third runtime the host knows nothing of is in
``test_host_third_runtime.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from nekopower.dsh import DshUnavailable
from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import make_host, new_work_goes_to, outbox, scripted_runtime, wait_status, wait_until
from tests.unit.nekopower.test_host_dsh_wiring import (
    Installation,
    _dispatch,
    _fallbacks,
    _host as _dsh_host,
    _report,
    _waiting_llm,
    _working,
    model_with_an_address,
)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _host(hosts: list[Any], tmp_path: Path, llm: Any, installation: Any = None, **kwargs: Any) -> Any:
    """A host with dsh there, whose new work goes to the built-in runtime: what is not asked for by name runs there."""
    return _dsh_host(hosts, tmp_path, llm, installation or Installation(), default=RUNTIME_BUILTIN, **kwargs)


async def _events(host: Any, commission_id: str, kind: str) -> list[dict[str, Any]]:
    await host.task_agents.settle()
    return [event.payload for event in await host.ledger.events(commission_id) if event.type == kind]


def _write_template(host: Any, name: str, *fields: str) -> None:
    directory = host.paths.space().templates_dir(None)
    directory.mkdir(parents=True, exist_ok=True)
    front = "\n".join((f"name: {name}", "description: for the test", *fields))
    (directory / f"{name}.md").write_text(f"---\n{front}\n---\nDo it well.\n", encoding="utf-8")


async def _at_rest(host: Any) -> None:
    await wait_until(lambda: not host.task_agents.running, what="its place being given back")


# ---------------------------------------------------------------------------
# A task agent the user makes
# ---------------------------------------------------------------------------


async def test_a_familiar_made_for_a_runtime_runs_there_and_the_others_do_not(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "one"), _report("ready", "two"), _report("ready", "three")])
    host = _host(hosts, tmp_path, llm)
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    assert (await host.ledger.get_session(made["session_id"])).wanted_runtime == RUNTIME_DSH
    plain = await host.open_session("Lan", "Diary")
    assert (await host.ledger.get_session(plain["session_id"])).wanted_runtime == ""

    done = await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "done")
    other = await wait_status(host, await _dispatch(host, "tidy the diary"), "done")
    assert (done.session_id, done.runtime) == (made["session_id"], RUNTIME_DSH)
    assert (other.session_id, other.runtime) == (plain["session_id"], RUNTIME_BUILTIN)

    # And the other way round: the built-in one by name, where new work goes to dsh.
    await host.set_default_runtime(RUNTIME_DSH)
    kept = await host.open_session("Lan", "Ledger", runtime=RUNTIME_BUILTIN)
    third = await wait_status(host, await _dispatch(host, "sum up the ledger"), "done")
    assert (third.session_id, third.runtime) == (kept["session_id"], RUNTIME_BUILTIN)


@pytest.mark.parametrize(
    ("runtime", "installed", "fields", "code"),
    [
        ("nowhere", True, (), "runtime_unknown"),
        (RUNTIME_DSH, False, (), "runtime_not_installed"),
        # dsh counts no requests, and starts its processes by one model for all.
        (RUNTIME_DSH, True, ("max_requests: 5",), "runtime_uncounted"),
        (RUNTIME_DSH, True, ("model: advanced",), "runtime_one_model"),
        (RUNTIME_DSH, True, (), None),
        (RUNTIME_BUILTIN, False, ("max_requests: 5", "model: advanced"), None),
    ],
)
async def test_a_runtime_that_cannot_take_a_kind_of_familiar_is_refused_when_it_is_named(
    hosts, tmp_path, monkeypatch, runtime, installed, fields, code
):
    from nekopower.host.role_models import Choice

    host = _host(hosts, tmp_path, ScriptedLLM(), Installation(installed=installed))
    _write_template(host, "tester", *fields)

    async def advanced(fallback: str = "") -> Choice:
        return Choice(slot="", agent=False, name="big", ident="x", free=False, tier="agent_advanced")

    monkeypatch.setattr(host.task_agents.role_models, "advanced_default", advanced)
    if code is None:
        made = await host.open_session("Lan", "Shop site", preset="tester", runtime=runtime)
        assert (await host.ledger.get_session(made["session_id"])).wanted_runtime == runtime
        return
    with pytest.raises(ValueError, match=f"^{code}$"):
        await host.open_session("Lan", "Shop site", preset="tester", runtime=runtime)
    # Nothing of it was made on the way to the refusal.
    assert await host.space.list_projects() == []


# ---------------------------------------------------------------------------
# A runtime that was asked for and cannot take the commission
# ---------------------------------------------------------------------------


async def test_what_keeps_its_runtime_from_coming_up_by_now_is_told_though_it_cannot_be_put_on_record_at_first(hosts, tmp_path, monkeypatch):
    """It was stuck before, on something else, and stands so until this is on record."""
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    # (Long enough for whoever says something to be through with it, as in earnest.)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.5)
    installation, tried, refused = Installation(), [], "dsh refused the session: no such directory"
    host = _host(hosts, tmp_path, ScriptedLLM(), installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    host.fake.behaviour["refuses"] = refused
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    installation.is_installed = False
    writes = host.task_agents._reporter.transition

    async def writing(cid: str, status: str, **values: Any) -> Any:
        if status == "blocked" and len(tried) < 3:
            tried.append((await host.ledger.get(cid)).status)
            raise OSError("the disk is full")
        return await writes(cid, status, **values)

    monkeypatch.setattr(host.task_agents._reporter, "transition", writing)
    assert not await host.tell(commission_id, "try once more")

    async def told() -> list[str]:
        return [row.payload["summary"] for row in await outbox(host, "task_result")]

    async def told_of_both() -> bool:
        return len(await told()) == 2

    await wait_until(told_of_both, what="what keeps it now being told")
    assert tried == ["blocked"] * 3
    assert [why["reason"] for why in await _events(host, commission_id, "runtime_unavailable")] == [refused, "dsh is not installed"]
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"]["reason"] == "dsh is not installed"
    assert (await host.ledger.get(commission_id)).status == "blocked" and "dsh is not installed" in (await told())[-1]


@pytest.mark.parametrize(
    ("by_now", "told_again"), [({"resets_at": 2000.0}, True), ({"account": "b"}, True), ({}, False)],
    ids=["back-at-another-time", "another-account", "the-same"],
)
async def test_when_its_account_is_back_is_on_record_as_of_now_though_it_cannot_be_put_there_at_first(
    hosts, tmp_path, monkeypatch, by_now, told_again,
):
    """It was stuck on that before, in the same words."""
    from nekopower.host.runtimes import RuntimeUnavailable

    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.5)
    tried, why = [], {"account": "a", "resets_at": 1000.0}
    host = _host(hosts, tmp_path, ScriptedLLM())
    agents = host.task_agents

    async def choosing(*_args: Any, **_more: Any) -> Any:
        raise RuntimeUnavailable(RUNTIME_DSH, "out of credit", "account_quota", why)

    monkeypatch.setattr(agents._runtimes, "choose", choosing)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)
    writes = agents._reporter.transition

    async def writing(cid: str, status: str, **values: Any) -> Any:
        if status == "blocked" and len(tried) < 3:
            tried.append(status)
            raise OSError("the disk is full")
        return await writes(cid, status, **values)

    monkeypatch.setattr(agents._reporter, "transition", writing)
    why.update(by_now)
    assert not await host.tell(commission_id, "try once more")
    await wait_until(lambda: not agents._rows_owed, what="what was owed being seen to")
    stuck = (await host.commission_detail(commission_id))["stuck_on_runtime"]
    assert (len(tried), stuck["account"]["id"], stuck["resets_at"]) == (3, why["account"], why["resets_at"])
    assert len(await outbox(host, "task_result")) == (2 if told_again else 1)


async def test_what_kept_its_runtime_from_coming_up_is_not_put_on_record_over_what_it_is_stuck_on_since(hosts, tmp_path, monkeypatch):
    """It was about to be, and it was at work again and over again in that while."""
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.5)
    installation, tried, about_to, goes_on = Installation(), [], asyncio.Event(), asyncio.Event()
    llm = ScriptedLLM([_report("blocked", "which colour?")])
    host = _host(hosts, tmp_path, llm, installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    host.fake.behaviour["refuses"] = "dsh refused the session: no such directory"
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    agents = host.task_agents
    writes, collects = agents._reporter.transition, agents._collect_report_media_artifacts

    async def writing(cid: str, status: str, **values: Any) -> Any:
        if status == "blocked" and len(tried) < 3:
            tried.append(status)
            raise OSError("the disk is full")
        return await writes(cid, status, **values)

    async def collecting(*args: Any, **more: Any) -> Any:
        if len(tried) == 3 and not about_to.is_set():
            about_to.set()
            await goes_on.wait()
        return await collects(*args, **more)

    monkeypatch.setattr(agents._reporter, "transition", writing)
    monkeypatch.setattr(agents, "_collect_report_media_artifacts", collecting)
    installation.is_installed = False
    assert not await host.tell(commission_id, "try once more")
    await asyncio.wait_for(about_to.wait(), 15)

    installation.is_installed = True
    host.fake.behaviour.clear()
    assert await host.tell(commission_id, "and again")

    async def is_stuck_on_the_colour() -> bool:
        return "which colour?" in (await outbox(host, "task_result"))[-1].payload["summary"]

    await wait_until(is_stuck_on_the_colour, what="its being stuck by its own word")
    await _at_rest(host)
    as_it_stands, told = await host.ledger.get(commission_id), await outbox(host, "task_result")
    goes_on.set()
    await wait_until(lambda: agents._returning is None or agents._returning.done(), what="what was owed being seen to")
    assert (await host.ledger.get(commission_id), await outbox(host, "task_result")) == (as_it_stands, told)
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"] is None


@pytest.mark.parametrize("stage", ["gone", "not ready", "refuses"])
async def test_a_commission_whose_runtime_does_not_come_up_is_stuck_and_the_user_can_give_it_to_the_built_in_one(
    hosts, tmp_path, stage
):
    llm = ScriptedLLM([_report("ready", "header fixed")])
    installation = Installation()
    host = _host(hosts, tmp_path, llm, installation)
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    if stage == "gone":
        installation.is_installed, reason, code = False, "dsh is not installed", "runtime_not_installed"
    elif stage == "not ready":
        reason, code = "dsh did not load the permission guard", "runtime_not_started"
        host.fake.behaviour["not_ready"] = DshUnavailable(reason)
    else:
        reason, code = "dsh refused the session: no such directory", "runtime_not_started"
        host.fake.behaviour["refuses"] = reason

    commission_id = await _dispatch(host, "fix the header of the shop site")
    stuck = await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    # Not a word went to a model, and nothing took its place.
    assert llm.requests == [] and await _fallbacks(host, commission_id) == []
    assert "dsh" in stuck.status_reason and reason in stuck.status_reason
    # With why, by a code the page has words for (journal-contract 3.6).
    assert await _events(host, commission_id, "runtime_unavailable") == [{"wanted": RUNTIME_DSH, "reason": reason, "code": code}]
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"] == {"wanted": RUNTIME_DSH, "reason": reason, "code": code}
    # She is told that it is stuck and on what.
    (told,) = await outbox(host, "task_result")
    assert told.payload["status"] == "blocked" and reason in told.payload["summary"]

    # Said more to, it is tried there again, and is stuck on what is wrong by now, which is told as well:
    # what was said is kept for when it starts.
    host.fake.behaviour.clear()
    installation.is_installed = True
    host.fake.behaviour["not_ready"] = DshUnavailable("dsh is out of date")
    assert not await host.tell(commission_id, "the blue one")
    await _at_rest(host)
    stuck = await host.ledger.get(commission_id)
    assert stuck.status == "blocked" and "dsh is out of date" in stuck.status_reason and llm.requests == []
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"]["reason"] == "dsh is out of date"
    assert "dsh is out of date" in (await outbox(host, "task_result"))[-1].payload["summary"]

    assert await host.give_to_builtin(commission_id)
    done = await wait_status(host, commission_id, "done")
    assert (done.runtime, done.result_summary) == (RUNTIME_BUILTIN, "header fixed")
    assert (await host.ledger.get_session(made["session_id"])).wanted_runtime == RUNTIME_BUILTIN
    assert await _events(host, commission_id, "runtime_changed") == [{"wanted": RUNTIME_DSH, "runtime": RUNTIME_BUILTIN}]
    # It was told what it is, and what was said to it since.
    opening = json.dumps(llm.requests[0])
    assert "fix the header of the shop site" in opening and "the blue one" in opening
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"] is None
    # What is over is not given to anyone, nor is what is not there.
    assert not await host.give_to_builtin(commission_id)
    with pytest.raises(LookupError):
        await host.give_to_builtin("nobody")


async def test_a_commission_stuck_on_its_runtime_goes_on_there_once_it_is_back(hosts, tmp_path):
    llm = ScriptedLLM([_report("blocked", "which colour?"), _report("ready", "done")])
    installation = Installation()
    host = _host(hosts, tmp_path, llm, installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    installation.is_installed = True
    assert await host.tell(commission_id, "try again")
    # Stuck once more, by its own word this time: that is not for another runtime to take over.
    await wait_until(lambda: len(llm.requests) == 1, what="its first run")
    stuck = await wait_status(host, commission_id, "blocked")
    await _at_rest(host)
    assert stuck.runtime == RUNTIME_DSH and (await host.commission_detail(commission_id))["stuck_on_runtime"] is None
    assert not await host.give_to_builtin(commission_id)

    # It has said something there. dsh gone now, it starts over in the built-in one, as any that began in dsh does.
    installation.is_installed = False
    assert await host.tell(commission_id, "blue")
    done = await wait_status(host, commission_id, "done")
    assert done.runtime == RUNTIME_BUILTIN
    assert [item["reason"] for item in await _fallbacks(host, commission_id)] == ["dsh is no longer installed"]


async def test_a_refusal_that_waits_behind_other_events_is_taken_in_before_the_commission_is_let_go(hosts, tmp_path, monkeypatch):
    from nekopower.host.task_agents import scheduling

    # As with a queue of events that is stalled for longer than a start waits for word of it.
    monkeypatch.setattr(scheduling, "_START_REFUSAL_WAIT_SECONDS", 0.0)
    host = _host(hosts, tmp_path, ScriptedLLM())
    host.fake.behaviour["refuses"] = "no such directory"
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    commission_id = await _dispatch(host, "fix the header of the shop site")
    assert "no such directory" in (await wait_status(host, commission_id, "blocked")).status_reason


async def test_a_commission_given_to_the_built_in_runtime_is_no_longer_stuck_on_the_other_whatever_comes_of_it(
    hosts, tmp_path, monkeypatch
):
    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "header fixed")]), installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    async def broken(model: Any, where: Any) -> Any:
        raise RuntimeError("no model is configured for task agents")

    with monkeypatch.context() as patched:
        patched.setattr(host.task_agents, "_choose_runtime", broken)
        # Given to it, which stands; that it did not start there is told of the commission.
        assert await host.give_to_builtin(commission_id)
    await _at_rest(host)
    assert "no model is configured" in (await host.ledger.get(commission_id)).status_reason
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"] is None
    assert await host.tell(commission_id, "go on")
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN


async def test_a_button_that_is_pressed_twice_gives_the_commission_once(hosts, tmp_path):
    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "header fixed")]), installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    pressed = await asyncio.gather(host.give_to_builtin(commission_id), host.give_to_builtin(commission_id))
    assert sorted(pressed) == [False, True]
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN
    assert len(await _events(host, commission_id, "runtime_changed")) == 1


async def test_a_commission_can_be_given_away_from_the_moment_it_is_said_to_be_stuck(hosts, tmp_path, monkeypatch):
    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "header fixed")]), installation)
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    settle, go_on = host.task_agents._settle_hold, asyncio.Event()

    async def later(session_id: str) -> None:
        await go_on.wait()
        await settle(session_id)

    monkeypatch.setattr(host.task_agents, "_settle_hold", later)
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    # It is on record and told, and its own hold on the session is not looked at yet.
    assert host.task_agents._held_by[made["session_id"]] == commission_id
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"]["wanted"] == RUNTIME_DSH
    assert await host.give_to_builtin(commission_id)
    go_on.set()
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN


async def test_a_session_another_commission_is_being_started_in_is_not_given_away(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([_report("ready", "page written")])
    installation = Installation()
    host = _host(hosts, tmp_path, llm, installation)
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    stuck = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, stuck, "blocked")
    await _at_rest(host)

    # dsh is back, and the next one is on its way into it: nothing is said in the session yet.
    installation.is_installed = True
    reached, go_on = asyncio.Event(), asyncio.Event()
    choose = host.task_agents._choose_runtime

    async def held(model: Any, where: Any) -> Any:
        reached.set()
        await go_on.wait()
        return await choose(model, where)

    monkeypatch.setattr(host.task_agents, "_choose_runtime", held)
    handing = asyncio.ensure_future(_dispatch(host, "write a privacy page, it goes on the shop site"))
    await asyncio.wait_for(reached.wait(), 10)
    assert (await host.commission_detail(stuck))["stuck_on_runtime"] is None
    assert not await host.give_to_builtin(stuck)
    assert (await host.ledger.get_session(made["session_id"])).wanted_runtime == RUNTIME_DSH
    go_on.set()
    assert (await wait_status(host, await handing, "done")).runtime == RUNTIME_DSH


async def test_what_a_retry_fails_of_is_what_it_is_said_to_have_failed_of(hosts, tmp_path, monkeypatch):
    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "header fixed")]), installation)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)

    async def broken(model: Any, where: Any) -> Any:
        raise RuntimeError("no model is configured for task agents")

    # Tried again, it fails of something else: that is no longer for another runtime to help with.
    with monkeypatch.context() as patched:
        patched.setattr(host.task_agents, "_choose_runtime", broken)
        assert not await host.tell(commission_id, "try again")
    failed = await host.ledger.get(commission_id)
    assert failed.status == "failed" and "no model is configured" in failed.status_reason
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"] is None
    await _at_rest(host)

    # And the other way round: failed of something else, it is stuck on the runtime by the next try, and she is told.
    before = len(await outbox(host, "task_result"))
    assert not await host.tell(commission_id, "and again")
    stuck = await host.ledger.get(commission_id)
    assert stuck.status == "blocked" and "dsh is not installed" in stuck.status_reason
    assert (await host.commission_detail(commission_id))["stuck_on_runtime"]["wanted"] == RUNTIME_DSH
    told = await outbox(host, "task_result")
    assert len(told) == before + 1 and "dsh is not installed" in told[-1].payload["summary"]
    await _at_rest(host)
    assert await host.give_to_builtin(commission_id)
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN


async def test_a_commission_is_not_given_to_the_built_in_runtime_once_its_session_went_on_elsewhere(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "page written"), _report("ready", "header fixed")])
    installation = Installation()
    host = _host(hosts, tmp_path, llm, installation)
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    stuck = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, stuck, "blocked")
    await _at_rest(host)

    # dsh is back, and the next commission of the same session runs there.
    installation.is_installed = True
    other = await wait_status(host, await _dispatch(host, "write a privacy page, it goes on the shop site"), "done")
    await _at_rest(host)
    assert (other.session_id, other.runtime) == (made["session_id"], RUNTIME_DSH)

    # What was said in the session is in dsh by now. The built-in runtime would not take the first one, so it is not offered.
    assert (await host.commission_detail(stuck))["stuck_on_runtime"] is None
    assert not await host.give_to_builtin(stuck)
    kept = await host.ledger.get_session(made["session_id"])
    assert kept.wanted_runtime == RUNTIME_DSH and (await host.ledger.get(stuck)).status == "blocked"
    # Said more to, it goes on where its session is.
    assert await host.tell(stuck, "go on")
    assert (await wait_status(host, stuck, "done")).runtime == RUNTIME_DSH


async def test_a_stuck_commission_waits_for_a_place_like_any_other_when_it_is_given_to_the_built_in_runtime(hosts, tmp_path):
    busy, release = _waiting_llm()
    after = ScriptedLLM([_report("ready", "header fixed")])
    picked: list[Any] = []

    def pick(spec: Any) -> Any:
        picked.append(spec)
        return busy if len(picked) == 1 else after

    installation = Installation()
    host = _host(hosts, tmp_path, pick, installation, max_task_agents=1)
    await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    installation.is_installed = False
    commission_id = await _dispatch(host, "fix the header of the shop site")
    await wait_status(host, commission_id, "blocked")
    await _at_rest(host)
    other = await _working(host)

    assert await host.give_to_builtin(commission_id)
    assert host.task_agents.queued == [commission_id] and (await host.ledger.get(commission_id)).status == "queued"
    # Pressed twice, it is given once.
    assert not await host.give_to_builtin(commission_id)
    release.set()
    await wait_status(host, other, "done")
    assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN


# ---------------------------------------------------------------------------
# A preset that names one
# ---------------------------------------------------------------------------


async def test_a_preset_may_name_the_runtime_and_whoever_makes_the_familiar_has_the_last_word(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "one"), _report("ready", "two")])
    installation = Installation()
    host = _host(hosts, tmp_path, llm, installation)
    _write_template(host, "designer", "runtime: dsh")
    listed = {item["name"]: item for item in await host.templates()}
    assert listed["designer"]["runtime"] == RUNTIME_DSH and listed["general"]["runtime"] == ""

    await host.open_session("Lan", "Shop site", preset="designer")
    await host.open_session("Lan", "Diary", preset="designer", runtime=RUNTIME_BUILTIN)
    assert (await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "done")).runtime == RUNTIME_DSH
    assert (await wait_status(host, await _dispatch(host, "tidy the diary"), "done")).runtime == RUNTIME_BUILTIN

    # By its preset it was asked for as well: it is not replaced.
    installation.is_installed = False
    await host.open_session("Lan", "Ledger", preset="designer")
    stuck = await wait_status(host, await _dispatch(host, "sum up the ledger"), "blocked")
    assert "dsh is not installed" in stuck.status_reason


@pytest.mark.parametrize(("runtime", "why"), [
    # Not there at all: that is what is wrong, and not what a runtime nobody knows might not do.
    ("nowhere", "nowhere is not installed"),
    (RUNTIME_DSH, "does not count model requests"),
])
async def test_a_preset_that_names_a_runtime_which_cannot_hold_to_it_leaves_its_commission_stuck_with_the_reason(
    hosts, tmp_path, runtime, why
):
    host = _host(hosts, tmp_path, ScriptedLLM())
    _write_template(host, "tester", f"runtime: {runtime}", "max_requests: 5")
    await host.open_session("Lan", "Shop site", preset="tester")
    stuck = await wait_status(host, await _dispatch(host, "fix the header of the shop site"), "blocked")
    assert why in stuck.status_reason and host.fake.dsh == [] and host.fake.builtin.created == []


async def test_a_familiar_asked_for_in_a_runtime_is_asked_for_there_again_when_it_is_recalled(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM())
    made = await host.open_session("Lan", "Shop site", runtime=RUNTIME_DSH)
    await host.ledger.dismiss_agent(made["session_id"])
    session, _agent, recalled = await host.ledger.recall_agent(
        made["session_id"], into={"kind": "line", "project": "Shop site"}
    )
    assert recalled and session.id != made["session_id"] and session.wanted_runtime == RUNTIME_DSH


@pytest.mark.parametrize(("line", "valid"), [
    ("runtime: codex", True), ("runtime: ''", True),
    ("runtime: 3", False), ("runtime: Some Agent", False), ("runtime: [dsh]", False),
])
async def test_the_runtime_a_preset_names_is_a_name_and_need_not_be_there(hosts, tmp_path, line, valid):
    host = _host(hosts, tmp_path, ScriptedLLM())
    _write_template(host, "designer", line)
    (listed,) = [item for item in await host.templates() if item["name"] == "designer"]
    assert listed["valid"] is valid and ("runtime is the name" in listed["error"]) is not valid


# ---------------------------------------------------------------------------
# A task agent another one starts
# ---------------------------------------------------------------------------


async def test_a_task_agent_is_started_in_dsh_by_its_name_from_the_built_in_runtime(hosts, tmp_path):
    """Through the driver of dsh itself, against the stand-in of its server."""
    from nekopower.dsh.driver import DshRuntime
    from nekopower.dsh.profile import DshLaunch

    lead, release = _waiting_llm()
    fake, home = Path(__file__).with_name("fake_dsh.py"), tmp_path / "dsh-home"
    home.mkdir()

    def dsh(on_event: Any, callbacks: Any, installation: Any) -> Any:
        return DshRuntime(
            on_event, callbacks,
            launch=lambda: DshLaunch(executable=Path(sys.executable), home=home, leading=(str(fake),)),
            environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"},
        )

    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: lead), task_agent_model=model_with_an_address,
        dsh=Installation(), dsh_runtime_factory=dsh, plugins_enabled=lambda: False,
    )
    hosts.append(host)
    new_work_goes_to(host, RUNTIME_BUILTIN)
    commission_id = await _working(host)

    started = await host.task_agents._cb_subagent_start(commission_id, {
        "description": "look at the tests", "runtime": RUNTIME_DSH,
        "prompt": 'Look at them.\n!host report {"status": "ready", "summary": "they pass"}',
    })
    (child,) = await host.ledger.select(parent_id=commission_id)
    done = await wait_status(host, child.id, "done")

    assert started == {"name": child.name} and (done.runtime, done.result_summary) == (RUNTIME_DSH, "they pass")
    kept = await host.ledger.get_session(done.session_id)
    assert (kept.kind, kept.wanted_runtime, kept.preset) == ("child", RUNTIME_DSH, "worker")
    assert (await host.ledger.get(commission_id)).runtime == RUNTIME_BUILTIN
    # On record with it from the start, and with the one that started it.
    assert await _events(host, child.id, "preset") == [{"runtime": RUNTIME_DSH}]
    (noted,) = await _events(host, commission_id, "subagent_started")
    assert noted["runtime"] == RUNTIME_DSH
    # Its result comes back to the one that started it, as any other's does.
    release.set()
    await wait_until(lambda: "they pass" in json.dumps(lead.requests), what="the result coming back")


async def test_what_is_said_to_a_task_agent_that_did_not_start_in_the_runtime_named_takes_it_up(hosts, tmp_path, monkeypatch):
    """That it failed could not be written then, and the user said more to it since."""
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr("config.nekopower_settings.OUTBOX_RETRY_MAX_SECONDS", 0.02)
    lead, release = _waiting_llm()
    # The one that is taken up again waits as well: with nothing left to answer it, it would be done and gone
    # within milliseconds, between two looks of the wait below.
    lead.add(*lead.turns[0])
    host = _host(hosts, tmp_path, lead, Installation())
    commission_id = await _working(host)
    agents, moves, full = host.task_agents, host.ledger.transition, [True]

    async def moving(of: str, status: str, **values: Any) -> Any:
        if status == "failed" and full:
            raise OSError("the disk is full")
        return await moves(of, status, **values)

    monkeypatch.setattr(host.ledger, "transition", moving)
    host.fake.behaviour["not_ready"] = DshUnavailable("dsh did not come up")
    with pytest.raises(RuntimeError, match="dsh did not come up"):
        await agents._cb_subagent_start(commission_id, {"description": "look", "prompt": "Look at them.", "runtime": RUNTIME_DSH})
    host.fake.behaviour.clear()
    (child,) = await host.ledger.select(parent_id=commission_id)
    assert child.status == "queued" and agents._rows_owed
    assert await host.tell(child.id, "try once more")
    full.clear()
    # On record as failed first, and taken up again with that: they are not made to say it once more.
    await wait_until(lambda: child.id in agents._sessions and agents._sessions[child.id].sent, what="its being taken up again")
    assert not agents._rows_owed and [event["to"] for event in await _events(host, child.id, "status")][:2] == ["failed", "working"]
    release.set()


async def test_a_task_agent_that_cannot_be_started_in_the_runtime_named_is_refused_by_the_tool(hosts, tmp_path):
    lead, release = _waiting_llm()
    installation = Installation()
    host = _host(hosts, tmp_path, lead, installation)
    _write_template(host, "tester", "max_requests: 5")
    _write_template(host, "designer", "runtime: dsh")
    commission_id = await _working(host)

    async def start(**asked: Any) -> Any:
        return await host.task_agents._cb_subagent_start(
            commission_id, {"description": "look", "prompt": "Look at them.", **asked}
        )

    for asked, why in (
        ({"runtime": "nowhere"}, "no runtime of that name"),
        ({"runtime": RUNTIME_DSH, "fork": True}, "name no runtime with it"),
        ({"runtime": RUNTIME_DSH, "preset": "tester"}, "does not count model requests"),
    ):
        with pytest.raises(RuntimeError, match=why):
            await start(**asked)
    # Refused before anything was filed for it.
    assert await host.ledger.select(parent_id=commission_id) == []

    # Found out as it starts: the tool says so, and nobody is told a second time by a message.
    host.fake.behaviour["not_ready"] = DshUnavailable("dsh did not come up")
    with pytest.raises(RuntimeError, match="dsh did not come up"):
        await start(runtime=RUNTIME_DSH)
    host.fake.behaviour.clear()
    host.fake.behaviour["refuses"] = "no such directory"
    with pytest.raises(RuntimeError, match="no such directory"):
        await start(runtime=RUNTIME_DSH)
    installation.is_installed = False
    with pytest.raises(RuntimeError, match="is not installed"):
        await start(runtime=RUNTIME_DSH)
    with pytest.raises(RuntimeError, match="is not installed"):
        await start(preset="designer")
    children = await host.ledger.select(parent_id=commission_id)
    assert len(children) == 3 and {child.status for child in children} == {"failed"}
    for child in children:
        assert await _fallbacks(host, child.id) == []
    assert host.task_agents._starts_awaited == {}
    release.set()
    await wait_status(host, commission_id, "done")
    assert "did not come up" not in json.dumps(lead.requests)


# ---------------------------------------------------------------------------
# The console, and what is on record
# ---------------------------------------------------------------------------


async def test_the_console_makes_a_familiar_for_a_runtime_and_gives_a_stuck_commission_to_the_built_in_one(hosts, tmp_path):
    import httpx2 as httpx
    from fastapi import FastAPI

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "header fixed")]), installation)

    async def get_host() -> Any:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: "token"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers={TOKEN_HEADER: "token"},
    ) as client:
        form = {"lanlan_name": "Lan", "name": "Shop site"}
        refused = await client.post("/console/familiars", json={**form, "runtime": "nowhere"})
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "runtime_unknown"
        assert (await client.post("/console/familiars", json={**form, "runtime": 3})).status_code == 400
        assert (await client.post("/console/familiars", json={**form, "runtime": RUNTIME_DSH})).status_code == 200
        installation.is_installed = False
        commission_id = await _dispatch(host, "fix the header of the shop site")
        await wait_status(host, commission_id, "blocked")
        await _at_rest(host)
        detail = (await client.get(f"/console/commissions/{commission_id}")).json()
        assert detail["stuck_on_runtime"] == {"wanted": RUNTIME_DSH, "reason": "dsh is not installed", "code": "runtime_not_installed"}

        assert (await client.post("/console/commissions/nobody/use-builtin")).status_code == 404
        assert (await client.post(f"/console/commissions/{commission_id}/use-builtin")).json() == {"success": True}
        assert (await wait_status(host, commission_id, "done")).runtime == RUNTIME_BUILTIN
        again = await client.post(f"/console/commissions/{commission_id}/use-builtin")
        assert again.status_code == 409 and again.json()["detail"]["code"] == "not_taken"


def test_what_was_kept_of_the_old_setting_is_the_built_in_runtime(tmp_path):
    from nekopower.host.runtime_settings import RuntimeSettingsStore

    path = tmp_path / "runtimes.json"
    store = RuntimeSettingsStore(path)
    assert store.read() == RUNTIME_BUILTIN
    for kept, read in (
        ('{"default": "dsh"}', RUNTIME_DSH), ('{"default": "auto"}', RUNTIME_BUILTIN),
        ('{"default": 3}', RUNTIME_BUILTIN), ('{"default": " "}', RUNTIME_BUILTIN),
        ("[]", RUNTIME_BUILTIN), ("{not json", RUNTIME_BUILTIN),
    ):
        path.write_text(kept, encoding="utf-8")
        assert store.read() == read
    asyncio.run(store.put(RUNTIME_DSH))
    assert asyncio.run(store.get()) == RUNTIME_DSH
    assert json.loads(path.read_text(encoding="utf-8"))["default"] == RUNTIME_DSH
