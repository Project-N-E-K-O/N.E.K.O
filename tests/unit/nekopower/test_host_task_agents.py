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

"""Task agents driven by the host: the real runtime in process, a scripted model."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config.prompts.prompts_nekopower import REPLY_LANGUAGE_SENTENCE
from config.prompts.prompts_nekopower_brain import (
    TASK_AGENT_FAILED_ERROR,
    TASK_AGENT_FAILED_FALLBACK_EN,
    TASK_AGENT_FAILED_NOTICE,
    TASK_AGENT_FAILED_WHY,
)
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, more, say
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    may_be_refused,
    outbox,
    scripted_runtime,
    scripts_by_commission,
    to_be_said,
    untold,
    wait_status,
    wait_until,
    was_sent,
)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _host(hosts: list[Any], tmp_path: Path, llm: Any, **kwargs: Any) -> Any:
    """A host with no plugins, so every dispatch goes to a task agent."""
    pick = llm if callable(llm) else (lambda spec: llm)
    kwargs.setdefault("task_agent_model", fake_model)
    kwargs.setdefault("decision_llm", FakeDecisionLLM())
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(pick), **kwargs)
    hosts.append(host)
    return host


async def _dispatch(host: Any, text: str, **kwargs: Any) -> Any:
    kwargs.setdefault("lanlan_name", "Lan")
    kwargs.setdefault("lang", "en")
    receipt = await host.dispatch(text, **kwargs)
    return receipt


def _report(status: str, summary: str, **extra: Any) -> list[Any]:
    return [call("report", {"status": status, "summary": summary, **extra}), finish("tool_calls")]


async def _events(host: Any, commission_id: str, kind: str | None = None) -> list[Any]:
    await host.task_agents.settle()
    return [event for event in await host.ledger.events(commission_id) if kind is None or event.type == kind]


def _gate() -> tuple[asyncio.Event, Any]:
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    return release, wait


class Parent(ScriptedLLM):
    """A scripted model of a session that starts task agents and waits for them as it is told to: by ending its turn.

    No tool waits for a task agent. What one hands back is brought to the session that started it
    by the host: before its next request where it is in a run, and as what starts its next run
    where it is idle. So after its first ``before`` turns (those that start them) this model ends
    its turn, with nothing reported, for as long as fewer than ``back`` of them have handed back,
    and goes on with its script once they have: whichever way the results came, and however early.

    The requests it answered by ending its turn are in ``waits`` and not among ``requests``: how
    many there are depends on how early a result came, and what a test reads is the turns of the
    script.
    """

    def __init__(self, turns: list[list[Any]] | None = None, *, before: int = 1, back: int = 1) -> None:
        super().__init__(turns)
        self.before, self.back = before, back
        self.waits: list[list[dict[str, Any]]] = []

    async def astream(self, messages: list[dict[str, Any]], **overrides: Any):  # noqa: ANN201
        if len(self.requests) >= self.before and json.dumps(messages).count("[child task agent ") < self.back:
            self.waits.append(copy.deepcopy(messages))
            for step in (say("waiting"), finish("stop")):
                yield step
            return
        async for step in super().astream(messages, **overrides):
            yield step


# ---------------------------------------------------------------------------
# From dispatch to result
# ---------------------------------------------------------------------------


async def test_nothing_runs_until_a_task_agent_is_needed(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM())

    await host.query("what is going on", lanlan_name="Lan")

    assert not host.task_agents.runtime_started
    assert not host.gateway.started
    assert host.task_agents.running == []


async def test_commission_goes_to_a_task_agent_and_its_report_ends_it(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "sorted 12 photos", details="in D:/Photos/by-month")])
    host = _host(hosts, tmp_path, llm)

    receipt = await _dispatch(host, "sort the photos in my downloads folder", user_text="can you sort my photos")

    assert receipt.kind == "accepted"
    # No plugin exists, so no model was asked how to route it.
    assert host.decision._llm.calls == []
    done = await wait_status(host, receipt.commission_id, "done")
    assert (done.route, done.runtime) == ("task_agent", "builtin")
    assert done.result_summary == "sorted 12 photos\nin D:/Photos/by-month"
    assert Path(done.workdir).is_dir()
    # The task agent was told what the commission is in the message that opens it: her
    # sentence and the user's words. Its system prompt says whom it works for, and nothing
    # of this commission: the session keeps it for the commissions that follow.
    request = llm.requests[0]
    assert request[-1]["content"].startswith(
        f"Commission {receipt.commission_id}\n"
        "sort the photos in my downloads folder\n"
        "What the user said: can you sort my photos"
    )
    assert "You work for Lan" in request[0]["content"]
    assert "sort the photos" not in request[0]["content"] and "can you sort my photos" not in request[0]["content"]
    # The session is the commission's own, under its id, and is closed again.
    session = await host.ledger.get_session(done.session_id)
    assert done.session_id == receipt.commission_id
    assert (session.kind, session.runtime, session.workdir, session.session_dir) == (
        "single",
        "builtin",
        done.workdir,
        done.session_dir,
    )
    assert [event.payload for event in await _events(host, receipt.commission_id, "opened")] == [
        {"session_id": receipt.commission_id}
    ]
    # The session is closed again and its place is free.
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")
    (report,) = await outbox(host, "task_result")
    assert report.payload["channel"] == "task_agent"
    assert (report.payload["status"], report.payload["success"]) == ("completed", True)
    assert report.payload["summary"] == "sorted 12 photos\nin D:/Photos/by-month"
    assert report.payload["delivery_mode"] == "proactive"
    kinds = [event.type for event in await _events(host, receipt.commission_id)]
    assert kinds[:3] == ["created", "decision", "orchestrated"] and kinds[3] == "status"
    assert {"started", "tool_start", "tool_end", "report", "ended"} <= set(kinds)


async def test_the_session_is_the_commission_and_lives_below_the_data_root(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "done")])
    host = _host(hosts, tmp_path, llm)

    receipt = await _dispatch(host, "tidy the desktop")
    done = await wait_status(host, receipt.commission_id, "done")

    session_dir = tmp_path / "nekopower" / "task_agents" / "projects" / "_daily" / "sessions" / receipt.commission_id
    assert (session_dir / "transcript.jsonl").is_file()
    ad_hoc_root = tmp_path / "nekopower" / "workspaces" / "_default" / "tasks"
    assert done.workdir is not None
    assert Path(done.workdir).is_dir()
    assert Path(done.workdir).parent == ad_hoc_root


async def test_run_that_ends_without_a_report_is_done_with_its_last_words(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([[say("All twelve photos are sorted."), finish()]]))

    receipt = await _dispatch(host, "sort the photos")

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "All twelve photos are sorted."
    (report,) = await outbox(host, "task_result")
    assert report.payload["summary"] == "All twelve photos are sorted."


@pytest.mark.parametrize("status, expected", [("blocked", "blocked"), ("failed", "failed")])
async def test_blocked_and_failed_reports(hosts, tmp_path, status, expected):
    host = _host(hosts, tmp_path, ScriptedLLM([_report(status, "the folder is on a drive that is not connected")]))

    receipt = await _dispatch(host, "sort the photos")

    ended = await wait_status(host, receipt.commission_id, expected)
    assert ended.result_summary == "the folder is on a drive that is not connected"
    (report,) = await outbox(host, "task_result")
    assert (report.payload["status"], report.payload["success"]) == (expected, False)
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")


async def test_delivery_follows_the_commission_setting_then_the_task_agents_wish(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "one", delivery="passive"), _report("ready", "two", delivery="passive")])
    host = _host(hosts, tmp_path, llm)

    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "done")
    second, _created = await host.ledger.create(
        lanlan_name="Lan", title="backup", dispatch_text="back up the notes", source="dispatch", delivery="silent"
    )
    await host.task_agents.submit(second)
    await wait_status(host, second.id, "done")

    reports = await outbox(host, "task_result")
    # The task agent asked for "passive": used where the commission says nothing,
    # overruled where the commission is set to silent (nothing is reported).
    assert [report.payload["delivery_mode"] for report in reports] == ["passive"]


async def test_progress_reports_are_recorded_and_change_nothing(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            [call("report", {"status": "progress", "summary": "half way"}), finish("tool_calls")],
            _report("ready", "all done"),
        ]
    )
    host = _host(hosts, tmp_path, llm)

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "done")

    reports = [event.payload["status"] for event in await _events(host, receipt.commission_id, "report")]
    assert reports == ["progress", "ready"]
    assert len(await outbox(host, "task_result")) == 1


async def test_a_progress_report_is_shown_with_its_commission_and_read_back_for_a_query(hosts, tmp_path):
    told: list[tuple[str, str]] = []
    llm = ScriptedLLM(
        [
            [call("report", {"status": "progress", "summary": "half way"}), finish("tool_calls")],
            _report("ready", "all done"),
        ]
    )
    host = _host(hosts, tmp_path, llm, on_milestone=lambda cid, text: told.append((cid, text)))

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "done")

    # Told while the work went on; nothing else of it changed (no report goes out for it).
    assert told == [(receipt.commission_id, "half way")]
    assert await host.ledger.latest_milestone(receipt.commission_id) == "half way"
    assert len(await outbox(host, "task_result")) == 1


async def test_text_increments_are_stored_as_one_row(hosts, tmp_path):
    words = [say(f"word{n} ") for n in range(50)]
    host = _host(hosts, tmp_path, ScriptedLLM([[*words, finish()]]))

    receipt = await _dispatch(host, "say fifty words")
    await wait_status(host, receipt.commission_id, "done")

    texts = await _events(host, receipt.commission_id, "text")
    assert len(texts) == 1
    assert texts[0].payload["text"] == "".join(f"word{n} " for n in range(50))


async def test_task_agent_that_cannot_be_started_fails_the_commission(hosts, tmp_path):
    def broken(on_event: Any, callbacks: Any) -> Any:
        raise RuntimeError("the runtime process could not be created")

    counted: list[str] = []

    async def meter(commission_id: str) -> bool:
        counted.append(commission_id)
        return True

    host = make_host(
        tmp_path,
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=broken,
        task_agent_meter=meter,
    )
    hosts.append(host)

    receipt = await _dispatch(host, "sort the photos", lang="zh-TW")

    failed = await wait_status(host, receipt.commission_id, "failed")
    assert "could not be started" in failed.status_reason
    assert host.task_agents.running == []
    # No request was made, so none of the free quota went on it.
    assert counted == []
    (report,) = await outbox(host, "task_result")
    assert report.payload["status"] == "failed"
    # She is told in English, as a model is told what happened, and the HUD shows it in her
    # dialogue's language; the error itself as it came. She is told at once.
    told, shown = _failed("start", "zh-TW", "the runtime process could not be created")
    assert (report.payload["summary"], report.payload["text"]) == (told, shown)
    assert report.payload["delivery_mode"] == "proactive" and "visibility" not in report.payload
    assert failed.result_summary == told


async def test_without_a_model_no_task_agent_is_available(hosts, tmp_path):
    from tests.unit.nekopower.host_fakes import no_model

    host = _host(hosts, tmp_path, ScriptedLLM(), task_agent_model=no_model)

    receipt = await _dispatch(host, "sort the photos")

    assert (receipt.kind, receipt.reason) == ("no_capability", "not_installed")
    assert not host.task_agents.runtime_started


async def test_switched_off_task_agents_are_not_available(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM(), task_agents_enabled=lambda: False)

    assert await host.task_agents.available() == (False, "not_enabled")
    assert (await _dispatch(host, "sort the photos")).kind == "no_capability"


# ---------------------------------------------------------------------------
# Places
# ---------------------------------------------------------------------------


async def test_default_limit_is_ten(hosts, tmp_path):
    from config.nekopower_settings import TASK_AGENT_MAX_CONCURRENT

    assert TASK_AGENT_MAX_CONCURRENT == 10
    assert _host(hosts, tmp_path, ScriptedLLM()).task_agents.limit == 10


async def test_a_raise_of_the_places_lets_more_work_at_once_until_it_runs_out(hosts, tmp_path):
    import time

    first_ten, the_rest = _gate()
    more, more_wait = _gate()
    picked: list[str] = []

    def pick(spec: Any) -> ScriptedLLM:
        picked.append(spec.session_id)
        return ScriptedLLM([[the_rest if len(picked) <= 10 else more_wait, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick)
    agents = host.task_agents
    early = [await _filed(host, f"sort the photos of {year}") for year in range(2010, 2020)]
    for commission in early:
        await agents.submit(commission)
    assert len(agents.running) == 10
    late = [await _filed(host, f"back up the notes of {month}") for month in range(1, 7)]
    await agents.submit(late[0])
    assert agents.queued == [late[0].id]

    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent", delta=5.0, duration_hours=1.0, reason="a busy afternoon"
    )
    # The next one handed over finds five more places, and the one that waited takes one of them.
    for commission in late[1:]:
        await agents.submit(commission)
    await wait_until(lambda: len(agents.running) == 15, what="fifteen at work")
    assert late[0].id in agents.running
    assert agents.queued == [late[5].id]

    # The raise runs out: those at work go on, and nothing more starts until fewer than ten are.
    later = time.time() + 2 * 3600.0
    host.governance._clock = lambda: later
    more.set()
    for commission in late[:5]:
        await wait_status(host, commission.id, "done")
    await agents.settle()
    assert len(agents.running) == 10 and agents.queued == [late[5].id]
    assert agents.limit == 10
    first_ten.set()
    await wait_status(host, late[5].id, "done")


async def test_a_raise_that_runs_out_while_places_are_given_out_starts_no_more(hosts, tmp_path, monkeypatch):
    first_ten, the_rest = _gate()
    picked: list[str] = []
    each: list[asyncio.Event] = []

    def pick(spec: Any) -> ScriptedLLM:
        picked.append(spec.session_id)
        if 10 < len(picked) <= 15:
            done = asyncio.Event()
            each.append(done)

            async def wait() -> None:
                await done.wait()

            return ScriptedLLM([[wait, say("done"), finish()]])
        return ScriptedLLM([[the_rest, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick)
    agents = host.task_agents
    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent", delta=5.0, duration_hours=1.0, reason="a busy afternoon"
    )
    for index in range(18):
        await agents.submit(await _filed(host, f"sort the photos of {2000 + index}"))
    assert len(agents.running) == 15 and len(agents.queued) == 3
    waiting = list(agents.queued)

    # The raise runs out while the first that waits is looked at before it starts
    # (``_note_writer``), with nothing read since.
    looked_at = {agents._session_of[commission_id] for commission_id in waiting}
    ran_out: list[bool] = []
    note_writer = agents._note_writer

    async def raised(limit_key: str, scope_key: str = "global") -> float:
        return 10.0 if ran_out else 15.0

    async def looking(session_id: Any, *args: Any, **kwargs: Any) -> Any:
        result = await note_writer(session_id, *args, **kwargs)
        if session_id in looked_at:
            ran_out.append(True)
        return result

    monkeypatch.setattr(host.governance, "effective_limit", raised)
    monkeypatch.setattr(agents, "_note_writer", looking)
    each[0].set()
    # Whether it starts is settled with nothing awaited after it is looked at.
    await wait_until(lambda: bool(ran_out), what="the first that waits looked at")
    await agents.settle()
    assert agents.queued == waiting and len(agents.running) == 14
    for done in each:
        done.set()
    first_ten.set()
    for commission_id in waiting:
        await wait_status(host, commission_id, "done", timeout=10)


async def test_one_settled_for_the_queue_as_a_raise_runs_out_waits_for_a_place(hosts, tmp_path, monkeypatch):
    import time

    first_ten, the_rest = _gate()
    five, five_wait = _gate()
    picked: list[str] = []

    def pick(spec: Any) -> ScriptedLLM:
        picked.append(spec.session_id)
        return ScriptedLLM([[five_wait if 10 < len(picked) <= 15 else the_rest, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick)
    agents = host.task_agents
    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent", delta=5.0, duration_hours=1.0, reason="a busy afternoon"
    )
    started = [await _filed(host, f"sort the photos of {2000 + index}") for index in range(15)]
    for commission in started:
        await agents.submit(commission)
    assert len(agents.running) == 15 and agents.queued == []

    # While the next one is settled for the queue, the raise runs out and five are done.
    settling, settled = asyncio.Event(), asyncio.Event()
    settle = agents._settle_for_the_queue

    async def held(commission_id: str) -> None:
        settling.set()
        await settled.wait()
        await settle(commission_id)

    monkeypatch.setattr(agents, "_settle_for_the_queue", held)
    late = await _filed(host, "back up the notes")
    handing = asyncio.ensure_future(agents.submit(late))
    await asyncio.wait_for(settling.wait(), 5)
    later = time.time() + 2 * 3600.0
    host.governance._clock = lambda: later
    five.set()
    for commission in started[10:]:
        await wait_status(host, commission.id, "done")
    await wait_until(lambda: len(agents.running) == 10, what="the five let go")
    settled.set()
    assert await handing is True
    assert agents.queued == [late.id] and len(agents.running) == 10
    first_ten.set()
    await wait_status(host, late.id, "done", timeout=10)


async def test_one_taken_up_again_after_a_raise_ran_out_waits_for_a_place(hosts, tmp_path):
    import time

    release, wait = _gate()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[wait, say("done"), finish()]]))
    agents = host.task_agents
    for year in range(2010, 2020):
        await agents.submit(await _filed(host, f"sort the photos of {year}"))
    assert len(agents.running) == 10
    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent", delta=5.0, duration_hours=1.0, reason="a busy afternoon"
    )
    await agents._read_limit()
    assert agents.limit == 15
    # The raise runs out with nothing handed over since: the places last read are fifteen still.
    later = time.time() + 2 * 3600.0
    host.governance._clock = lambda: later
    blocked = await _filed(host, "back up the notes")
    await host.ledger.transition(blocked.id, "working", reason="test")
    await host.ledger.transition(blocked.id, "blocked", reason="test")

    assert await agents.tell(blocked.id, "try again") is True
    assert agents.queued == [blocked.id] and len(agents.running) == 10
    release.set()
    await wait_status(host, blocked.id, "done", timeout=10)


async def test_the_places_stay_the_default_when_governance_cannot_be_read(hosts, tmp_path, monkeypatch, caplog):
    import logging

    host = _host(hosts, tmp_path, ScriptedLLM())
    agents = host.task_agents
    await host.governance.apply_limit_bonus(
        limit_key="task_agent_max_concurrent", delta=5.0, duration_hours=1.0, reason="a busy afternoon"
    )
    await agents._read_limit()
    assert agents.limit == 15

    async def broken(*_args: Any, **_kwargs: Any) -> float:
        raise RuntimeError("the ledger is locked")

    monkeypatch.setattr(host.governance, "effective_limit", broken)
    with caplog.at_level(logging.DEBUG):
        await agents._read_limit()
    assert agents.limit == 10
    # The raise counts no more: said where it is seen by default.
    lapsed = [record for record in caplog.records if "back to the default" in record.getMessage()]
    assert [record.levelno for record in lapsed] == [logging.WARNING]
    # Failing again, with nothing granted that is lost, is no news.
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        await agents._read_limit()
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_commissions_beyond_the_limit_wait_in_the_queue(hosts, tmp_path):
    release, wait = _gate()
    scripts = {
        "sort the photos": ScriptedLLM([[wait, say("photos sorted"), finish()]]),
        "back up the notes": ScriptedLLM([[say("notes backed up"), finish()]]),
        "empty the recycle bin": ScriptedLLM([[say("bin emptied"), finish()]]),
    }
    seen: list[str] = []
    pick = scripts_by_commission(scripts, seen)

    host = _host(hosts, tmp_path, pick, max_task_agents=1)

    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _dispatch(host, "back up the notes")
    # Each has a session of its own: which is queued first is which is ready first.
    await host.brain.settle()
    third = await _dispatch(host, "empty the recycle bin")
    await host.brain.settle()

    # One place: the other two are registered and wait.
    assert host.task_agents.running == [first.commission_id]
    assert host.task_agents.queued == [second.commission_id, third.commission_id]
    assert (await host.ledger.get(second.commission_id)).status == "queued"
    await wait_until(lambda: seen == ["sort the photos"], what="the first commission being asked about")

    release.set()
    await wait_status(host, first.commission_id, "done")
    await wait_status(host, second.commission_id, "done")
    await wait_status(host, third.commission_id, "done")
    # Started in the order they were queued, one at a time.
    assert seen == ["sort the photos", "back up the notes", "empty the recycle bin"]
    assert host.task_agents.queued == []


async def test_a_queued_commission_can_be_stopped_before_it_starts(hosts, tmp_path):
    release, wait = _gate()
    started: list[str] = []

    def pick(spec: Any) -> ScriptedLLM:
        started.append(spec.session_id)
        return ScriptedLLM([[wait, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _dispatch(host, "back up the notes")
    await host.brain.settle()

    await host.abort(second.commission_id)
    release.set()
    await wait_status(host, first.commission_id, "done")
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")

    assert (await host.ledger.get(second.commission_id)).status == "cancelled"
    assert started == [first.commission_id]


async def _filed(host: Any, text: str, **values: Any) -> Any:
    values.setdefault("route", "task_agent")
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title=text, dispatch_text=text, source="dispatch", **values
    )
    return commission


async def _own_key_model() -> dict[str, Any]:
    return {"model": "fake-model", "api_key": "sk-the-users-own"}


# What a failed model request of a task agent says (``LLMClientProvider``).
KEY_REFUSED = "AuthenticationError: Error code: 401 - {'error': {'message': 'Incorrect API key provided'}}"
QUOTA_USED_UP = "RateLimitError: Error code: 429 - {'error': {'type': 'insufficient_quota'}}"
RATE_LIMITED = "RateLimitError: Error code: 429 - Rate limit reached, try again in 20s"


def _failed(said: str, lang: str, detail: str = "") -> tuple[str, str]:
    """What she is told of a commission that failed for a reason of the host's own, and the English HUD fallback."""
    del lang
    told = TASK_AGENT_FAILED_NOTICE.format(why=TASK_AGENT_FAILED_WHY[said])
    words = TASK_AGENT_FAILED_FALLBACK_EN
    shown = words[said]
    if detail:
        told += TASK_AGENT_FAILED_ERROR.format(detail=detail)
        shown += words["error"].format(detail=detail)
    return told, shown


def _slow_model() -> tuple[asyncio.Event, asyncio.Event, Any]:
    """A model configuration whose first read waits until released."""
    entered = asyncio.Event()
    release = asyncio.Event()
    reads: list[int] = []

    async def model() -> dict[str, Any]:
        reads.append(1)
        if len(reads) == 1:
            entered.set()
            await release.wait()
        return await fake_model()

    return entered, release, model


async def test_commissions_handed_over_at_once_do_not_overrun_the_limit(hosts, tmp_path):
    release, wait = _gate()
    started: list[str] = []

    def pick(spec: Any) -> ScriptedLLM:
        started.append(spec.session_id)
        return ScriptedLLM([[wait, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    first = await _filed(host, "sort the photos")
    second = await _filed(host, "back up the notes")

    await asyncio.gather(host.task_agents.submit(first), host.task_agents.submit(second))

    assert host.task_agents.running == [first.id]
    assert host.task_agents.queued == [second.id]
    assert (await host.ledger.get(second.id)).status == "queued"
    release.set()
    await wait_status(host, second.id, "done")
    assert started == [first.id, second.id]


async def test_a_place_freed_by_a_stop_during_preparation_goes_to_the_queue(hosts, tmp_path):
    entered, release, model = _slow_model()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]), task_agent_model=model, max_task_agents=1)
    first = await _filed(host, "sort the photos")
    second = await _filed(host, "back up the notes")
    handing = asyncio.ensure_future(host.task_agents.submit(first))
    await asyncio.wait_for(entered.wait(), 5)
    await host.task_agents.submit(second)
    assert host.task_agents.queued == [second.id]

    # Stopped while its session is still being prepared.
    await host.ledger.transition(first.id, "cancelled", reason="stopped by the user")
    await host.task_agents.abort(first.id)
    release.set()
    _ = await handing

    await wait_status(host, second.id, "done", timeout=5)
    assert (await host.ledger.get(first.id)).status == "cancelled"


async def test_a_place_freed_by_a_cancelled_start_goes_to_the_queue(hosts, tmp_path):
    entered, release, model = _slow_model()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]), task_agent_model=model, max_task_agents=1)
    first = await _filed(host, "sort the photos")
    await host.ledger.transition(first.id, "working", reason="test")
    await host.ledger.transition(first.id, "blocked", reason="test")
    second = await _filed(host, "back up the notes")
    # A start that is itself cancelled while the session is prepared (callers
    # run starts as shielded tasks, so this is a shutdown cancelling them).
    await host.task_agents._give_session(first)
    assert host.task_agents._take_place(first.id)
    starting = asyncio.ensure_future(host.task_agents._start(first.id, begun=True))
    await asyncio.wait_for(entered.wait(), 5)
    await host.task_agents.submit(second)
    assert host.task_agents.queued == [second.id]

    starting.cancel()
    await asyncio.gather(starting, return_exceptions=True)
    release.set()

    await wait_status(host, second.id, "done", timeout=5)
    assert (await host.ledger.get(first.id)).status == "blocked"


# ---------------------------------------------------------------------------
# Stopping
# ---------------------------------------------------------------------------


async def test_stopping_closes_the_session_and_nothing_overwrites_cancelled(hosts, tmp_path):
    release, wait = _gate()
    llm = ScriptedLLM([[wait, *_report("ready", "sorted anyway")]])
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "working")
    await wait_until(lambda: len(llm.requests) == 1, what="the model request")

    stopped = await _dispatch(host, "stop sorting the photos")

    assert stopped.kind == "stopped"
    assert stopped.commission_id == receipt.commission_id
    await wait_until(lambda: host.task_agents.running == [], what="the session being closed")
    release.set()
    await host.brain.settle()
    after = await host.ledger.get(receipt.commission_id)
    assert (after.status, after.result_summary) == ("cancelled", None)
    assert await outbox(host, "task_result") == []
    ended = [event.payload["reason"] for event in await _events(host, receipt.commission_id, "ended")]
    assert ended[-1] == "closed"


async def test_shutting_the_host_down_fails_what_was_under_way(tmp_path):
    release, wait = _gate()
    host = make_host(
        tmp_path,
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=scripted_runtime(lambda spec: ScriptedLLM([[wait, say("done"), finish()]])),
    )
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "working")
    path = host.ledger.path

    await host.shutdown()
    release.set()

    from nekopower.host.ledger import Ledger

    again = Ledger(path)
    try:
        commission = await again.get(receipt.commission_id)
    finally:
        await again.close()
    # Not "cancelled": nobody stopped it.
    assert (commission.status, commission.status_reason) == ("failed", "the host was shut down")


async def test_shutting_task_agents_down_fails_what_was_queued(hosts, tmp_path):
    release, wait = _gate()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[wait, say("done"), finish()]]), max_task_agents=1)
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _dispatch(host, "back up the notes")
    await host.brain.settle()
    assert host.task_agents.queued == [second.commission_id]

    await host.task_agents.shutdown()
    release.set()

    queued = await host.ledger.get(second.commission_id)
    assert (queued.status, queued.status_reason) == ("failed", "the host was shut down")


async def test_nothing_is_started_after_shutting_down(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))
    await host.task_agents.shutdown()
    blocked = await _filed(host, "sort the photos")
    await host.ledger.transition(blocked.id, "working", reason="test")
    await host.ledger.transition(blocked.id, "blocked", reason="test")
    fresh = await _filed(host, "back up the notes")

    assert await host.task_agents.tell(blocked.id, "try again") is False
    await host.task_agents.submit(fresh)

    assert not host.task_agents.runtime_started
    assert host.task_agents.running == [] and host.task_agents.queued == []
    assert (await host.ledger.get(blocked.id)).status == "blocked"
    after = await host.ledger.get(fresh.id)
    assert (after.status, after.status_reason) == ("failed", "the host was shut down")


async def test_stopping_while_the_session_comes_up_gives_it_no_work(hosts, tmp_path):
    llm = ScriptedLLM([_report("ready", "sorted anyway")])
    inner = scripted_runtime(lambda spec: llm)
    may_start = asyncio.Event()
    starting = asyncio.Event()

    class SlowStart:
        """A runtime whose first session waits for its process to come up."""

        def __init__(self, on_event: Any, callbacks: Any) -> None:
            self.inner = inner(on_event, callbacks)

        async def start(self, spec: Any) -> None:
            starting.set()
            await may_start.wait()
            await self.inner.start(spec)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

    counted: list[str] = []

    async def meter(commission_id: str) -> bool:
        counted.append(commission_id)
        return True

    host = make_host(
        tmp_path,
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=SlowStart,
        task_agent_meter=meter,
    )
    hosts.append(host)
    receipt = await _dispatch(host, "sort the photos")
    await asyncio.wait_for(starting.wait(), 5)

    await host.abort(receipt.commission_id)
    may_start.set()
    await wait_until(lambda: not host.task_agents._starting, what="the start being over")
    await wait_until(lambda: host.task_agents.running == [], what="the place being freed")
    await wait_until(lambda: not host.task_agents._builtin_runtime.inner.core._sessions, what="the session being closed")
    await host.task_agents.settle()

    assert llm.requests == []
    assert (await host.ledger.get(receipt.commission_id)).status == "cancelled"
    # Stopped before its first request: none of the free quota went on it.
    assert counted == []


# ---------------------------------------------------------------------------
# Questions and permissions
# ---------------------------------------------------------------------------


async def test_question_for_the_user_waits_and_the_answer_goes_back(hosts, tmp_path):
    questions = [
        {"id": "how", "question": "Sort by month or by place?", "options": [{"label": "month"}, {"label": "place"}]}
    ]
    llm = ScriptedLLM(
        [
            [call("ask_user_question", {"questions": questions}), finish("tool_calls")],
            _report("ready", "sorted by month"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")

    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    # (Which question it is: what an answer is read against.)
    asked_id = question.pop("id")
    assert asked_id and question == {"kind": "questions", "questions": questions}
    (asked,) = await outbox(host, "question")
    assert asked.payload["task_id"] == receipt.commission_id
    assert asked.payload["question"]["questions"] == questions
    view = await host.query("", lanlan_name="Lan", lang="en")
    assert "waiting for the user to answer: Sort by month or by place?" in view.text

    answered = await _dispatch(host, "answer: by month please")

    assert answered.kind == "answered"
    assert answered.commission_id == receipt.commission_id
    await wait_status(host, receipt.commission_id, "done")
    tool_result = llm.requests[1][-1]["content"]
    raw_json, sep, reminder = tool_result.partition("\n\n<system-reminder>")
    assert sep and "read the answers carefully" in reminder.lower()
    assert json.loads(raw_json) == {
        "answers": [{"id": "how", "selected": ["month"], "custom": "answer: by month please"}]
    }
    statuses = [event.payload["to"] for event in await _events(host, receipt.commission_id, "status")]
    assert statuses == ["working", "waiting_user", "working", "done"]


async def test_a_question_cleared_after_its_commission_failed_does_not_set_it_working(hosts, tmp_path):
    questions = [{"id": "how", "question": "Sort by month or by place?", "options": [{"label": "month"}]}]
    llm = ScriptedLLM([[call("ask_user_question", {"questions": questions}), finish("tool_calls")]])
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    session = host.task_agents._sessions[receipt.commission_id]
    await wait_until(lambda: session.question is not None, what="the question waiting")

    # Failed while the question waits (as shutting down does), then the
    # callback that waited is given up on.
    await host.ledger.transition(receipt.commission_id, "failed", reason="the host was shut down")
    transition = host.ledger.transition
    cleanups: list[Any] = []

    async def recording(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if fields.get("reason") == "the user answered":
            cleanups.append(moved)
        return moved

    host.ledger.transition = recording
    session.question.cancel()

    # Checked once the question's cleanup has written (or been refused) its status.
    await wait_until(lambda: cleanups, what="the question's cleanup")
    assert not cleanups[0].applied
    assert (await host.ledger.get(receipt.commission_id)).status == "failed"


async def test_waiting_report_keeps_the_session_for_the_answer(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")

    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    asked_id = question.pop("id")
    assert asked_id and question == {"kind": "report", "question": "Which folder holds the photos?", "details": ""}
    assert host.task_agents.running == [receipt.commission_id]
    assert len(await outbox(host, "question")) == 1

    answered = await _dispatch(host, "answer: the photos are in D:/Camera")

    assert answered.kind == "answered"
    await wait_status(host, receipt.commission_id, "done")
    assert {"role": "user", "content": "answer: the photos are in D:/Camera"} in llm.requests[1]


async def _waiting_and_closed(host: Any, text: str) -> str:
    """Dispatch, wait for the ``waiting`` report, then close the idle session as an idle runtime does."""
    receipt = await _dispatch(host, text)
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    await host.task_agents._builtin_runtime.close(receipt.commission_id)
    await host.task_agents.settle()
    assert receipt.commission_id not in host.task_agents.running
    assert (await host.ledger.get(receipt.commission_id)).status == "waiting_user"
    return receipt.commission_id


async def _waiting_and_closed_after_dispatch(host: Any, commission_id: str) -> str:
    """Close the idle session of a commission already waiting, as an idle runtime does."""
    await wait_until(lambda: _ended(host, commission_id), what="the asking run ending")
    await host.task_agents._builtin_runtime.close(commission_id)
    await host.task_agents.settle()
    assert commission_id not in host.task_agents.running
    assert (await host.ledger.get(commission_id)).status == "waiting_user"
    return commission_id


async def test_an_answer_kept_for_a_wake_up_that_never_ran_survives_the_session_closing(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    session = host.task_agents._sessions[receipt.commission_id]
    # A child's result was steered to wake it, so the answer is kept for the
    # end of that run; the runtime is exiting and the run never comes.
    session.run_ended = False
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    assert untold(host, receipt.commission_id) == ["the photos are in D:/Camera"]

    await host.task_agents._builtin_runtime.close(receipt.commission_id)

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert {"role": "user", "content": "the photos are in D:/Camera"} in llm.requests[1]



async def test_an_answer_held_by_a_closing_session_survives_its_runtime_going_away(hosts, tmp_path):
    # As above, but the runtime process exits before the close comes back:
    # the session ends as that close would have, and the answer it held is
    # not lost. The waiting commission is not failed for it either.
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    session = host.task_agents._sessions[receipt.commission_id]
    session.run_ended = False
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    assert untold(host, receipt.commission_id) == ["the photos are in D:/Camera"]
    # The host asked for the close (a stop, say; an idle runtime closes with
    # an ordinary closed event instead) and the runtime process went away
    # before answering. Mark the host session as closing first (matching
    # _close_session), then drop the old session from the in-process runtime
    # without emitting its "closed" event so it is already gone when the host
    # sees PROCESS_EXITED_ERROR and cannot race with the resumed session
    # started to be told the answer.
    session.closing = True
    runtime = host.task_agents._builtin_runtime
    runtime.core._sessions[receipt.commission_id]._emit_sink = lambda _event: None
    await runtime.close(receipt.commission_id)
    await host.task_agents.settle()
    assert receipt.commission_id not in runtime.core._sessions
    assert receipt.commission_id in host.task_agents._sessions
    assert untold(host, receipt.commission_id) == ["the photos are in D:/Camera"]

    await host.task_agents._handle(
        {"type": "ended", "session_id": receipt.commission_id, "reason": "error", "error": PROCESS_EXITED_ERROR}
    )

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert {"role": "user", "content": "the photos are in D:/Camera"} in llm.requests[1]

async def test_an_answer_sent_to_a_session_that_closes_before_taking_it_takes_it_up_again(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    runtime = host.task_agents._builtin_runtime
    prompt = runtime.prompt
    sent: list[str] = []

    async def lost(session_id: str, text: str, **_options: Any) -> None:
        # The idle runtime is closing the session: the prompt never lands, and
        # its refusal comes after "closed", when there is no session to fail.
        sent.append(text)

    runtime.prompt = lost
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    runtime.prompt = prompt
    assert sent == ["the photos are in D:/Camera"]
    assert (await host.ledger.get(receipt.commission_id)).status == "working"

    await runtime.close(receipt.commission_id)

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert {"role": "user", "content": "the photos are in D:/Camera"} in llm.requests[1]
    (_first, again) = await _events(host, receipt.commission_id, "started")
    assert again.payload["resumed"] is True


@pytest.mark.parametrize(
    "said", [{"type": "context", "used": 9000, "window": 200_000}, {"type": "work", "seconds": 3.0, "messages": 1}, {"type": "retrying"}],
    ids=["context", "work", "retrying"],
)
@pytest.mark.parametrize("closes", [False, True], ids=["as-its-status-is-written", "as-the-session-closes"])
async def test_how_a_session_stands_is_no_sign_that_it_took_the_answer(hosts, tmp_path, said, closes):
    """Told how full its context is, how much work it took, or that it cannot reach its service, just then: the answer is sent all the same, or told again."""
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    manager, runtime, transition = host.task_agents, host.task_agents._builtin_runtime, host.ledger.transition
    prompt = runtime.prompt

    async def tell() -> None:
        manager._on_runtime_event({**said, "session_id": receipt.commission_id, "seq": 9})
        await manager.settle()

    async def transition_as_it_is_told(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if fields.get("reason") == "the user answered":
            await tell()
        return moved

    async def lost(session_id: str, text: str, **_options: Any) -> None:
        return None

    if closes:
        runtime.prompt = lost
    else:
        host.ledger.transition = transition_as_it_is_told
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    if closes:
        # The prompt never landed: told so as the session closes, and nothing else of it.
        runtime.prompt = prompt
        await tell()
        await runtime.close(receipt.commission_id)

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert json.dumps(llm.requests[1], ensure_ascii=False).count("the photos are in D:/Camera") == 1
    # Kept as it was told, without what the host notes on an event for itself.
    of = f"session:{done.session_id}" if said["type"] == "context" else receipt.commission_id
    kept = await host.ledger.run(lambda conn: conn.execute("SELECT payload FROM events WHERE commission_id = ? AND type = ?", (of, said["type"])).fetchall())
    assert [json.loads(row[0] or "{}") for row in kept] == [{key: value for key, value in said.items() if key != "type"}]


async def test_an_answer_whose_session_closes_while_its_status_is_written_takes_it_up_again(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    runtime = host.task_agents._builtin_runtime
    transition = host.ledger.transition

    async def transition_while_closing(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if fields.get("reason") == "the user answered":
            # The idle runtime closes the session while the answer's status
            # is being written; its "closed" is handled before the answer goes on.
            await runtime.close(commission_id)
            await wait_until(lambda: commission_id not in host.task_agents._sessions, what="the session released")
        return moved

    host.ledger.transition = transition_while_closing

    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    # Taken up again once, with the answer sent once.
    sent = json.dumps(llm.requests[1], ensure_ascii=False)
    assert sent.count("the photos are in D:/Camera") == 1
    (_first, again) = await _events(host, receipt.commission_id, "started")
    assert again.payload["resumed"] is True


async def test_two_answers_at_once_hand_over_one_of_them(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")

    answered = await asyncio.gather(
        host.answer(receipt.commission_id, "the photos are in D:/Camera"),
        host.answer(receipt.commission_id, "or maybe in E:/Phone"),
    )

    # The first is its next work; the second finds it no longer waiting.
    assert answered == [True, False]
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert {"role": "user", "content": "the photos are in D:/Camera"} in llm.requests[1]


async def test_a_second_answer_while_the_asking_run_winds_down_does_not_replace_the_first(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    session = host.task_agents._sessions[receipt.commission_id]
    # As while the run that asked is still winding down.
    session.run_ended = False

    first = await host.answer(receipt.commission_id, "the photos are in D:/Camera")
    second = await host.answer(receipt.commission_id, "or maybe in E:/Phone")

    assert (first, second) == (True, False)
    assert untold(host, receipt.commission_id) == ["the photos are in D:/Camera"]
    await host.task_agents._builtin_runtime.close(receipt.commission_id)
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    sent = json.dumps(llm.requests[1], ensure_ascii=False)
    assert "the photos are in D:/Camera" in sent
    assert "E:/Phone" not in sent


async def test_an_answer_kept_when_its_session_closes_is_not_displaced_by_a_later_one(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    session = host.task_agents._sessions[receipt.commission_id]
    session.run_ended = False
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    handle = host.task_agents._handle
    later: list[bool] = []

    async def answer_right_after_closing(event: dict[str, Any]) -> None:
        await handle(event)
        if event.get("type") == "ended" and event.get("reason") == "closed" and not later:
            # The kept answer is about to take it up again, but has not started yet.
            later.append(await host.answer(receipt.commission_id, "or maybe in E:/Phone"))

    host.task_agents._handle = answer_right_after_closing
    await host.task_agents._builtin_runtime.close(receipt.commission_id)

    done = await wait_status(host, receipt.commission_id, "done")
    assert later == [False]
    assert done.result_summary == "sorted D:/Camera"
    sent = json.dumps(llm.requests[1], ensure_ascii=False)
    assert "the photos are in D:/Camera" in sent
    assert "E:/Phone" not in sent


async def test_two_answers_at_once_to_a_closed_session_take_it_up_with_one_of_them(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    commission_id = await _waiting_and_closed(host, "sort the photos")

    answered = await asyncio.gather(
        host.answer(commission_id, "the photos are in D:/Camera"),
        host.answer(commission_id, "or maybe in E:/Phone"),
    )

    # The second is not passed on as an addition to the first.
    assert answered == [True, False]
    done = await wait_status(host, commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    sent = json.dumps(llm.requests[1], ensure_ascii=False)
    assert "the photos are in D:/Camera" in sent
    assert "E:/Phone" not in sent


async def test_what_is_passed_on_while_a_session_starts_follows_its_first_work(hosts, tmp_path):
    scripts = {
        "warm up": ScriptedLLM([[say("warm"), finish()]]),
        "back up the notes": ScriptedLLM([[say("notes backed up"), finish()], [say("ok"), finish()]]),
    }

    pick = scripts_by_commission(scripts)

    host = _host(hosts, tmp_path, pick)
    warm = await _dispatch(host, "warm up")
    await wait_status(host, warm.commission_id, "done")
    # Its session closed and released before the close is replaced: done is
    # written before the close is asked for.
    await wait_until(lambda: warm.commission_id not in host.task_agents._sessions, what="the warm-up session leaving")
    runtime = host.task_agents._builtin_runtime
    sent: list[tuple[str, str]] = []
    start, prompt, steer = runtime.start, runtime.prompt, runtime.steer
    release = asyncio.Event()

    async def slow_start(spec: Any) -> Any:
        await release.wait()
        return await start(spec)

    async def record_prompt(session_id: str, text: str, **options: Any) -> Any:
        sent.append(("prompt", text))
        return await prompt(session_id, text, **options)

    async def record_steer(session_id: str, text: str, **options: Any) -> Any:
        sent.append(("steer", text))
        return await steer(session_id, text, **options)

    runtime.start, runtime.prompt, runtime.steer = slow_start, record_prompt, record_steer
    second = await _filed(host, "back up the notes")
    await host.ledger.transition(second.id, "working", reason="test")
    await host.ledger.transition(second.id, "blocked", reason="test")

    taking_up = asyncio.ensure_future(host.task_agents.tell(second.id, "put it on drive E:"))
    # Recorded as working before the runtime has opened the session.
    await wait_status(host, second.id, "working")
    told = await host.task_agents.tell(second.id, "and skip the drafts")
    await host.task_agents._tell_parent(
        SimpleNamespace(parent_id=second.id, name="agent-9", id="child", source="task_agent"), "completed", "drafts listed"
    )
    release.set()

    assert told is True
    assert await taking_up is True
    await wait_until(lambda: len(sent) == 3, what="the work and both notes being sent")
    # Nothing reaches the session before its first work does. It never had a
    # session, so it starts over, told what the commission is.
    assert sent[0][0] == "prompt"
    assert sent[0][1].startswith(f"Commission {second.id}\nback up the notes\n")
    assert sent[0][1].endswith("\n\nput it on drive E:")
    assert sent[1] == ("steer", "and skip the drafts")
    assert sent[2][0] == "steer" and "drafts listed" in sent[2][1]


async def test_what_the_user_added_while_it_was_queued_stays_when_the_quota_is_used_up(hosts, tmp_path):
    release, wait = _gate()
    allowed = {"sort the photos": True, "back up the notes": False}

    def pick(spec: Any) -> ScriptedLLM:
        return ScriptedLLM([[wait, say("done"), finish()]])

    host = _host(hosts, tmp_path, pick, max_task_agents=1)

    async def meter(commission_id: str) -> bool:
        commission = await host.ledger.get(commission_id)
        return allowed[commission.dispatch_text]

    host.task_agents._meter = meter
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _dispatch(host, "back up the notes")
    # Queued behind the first: what is passed on now (a child's report, a
    # note) waits for its start.
    await to_be_said(host, second.commission_id, "skip the drafts")
    release.set()
    await wait_status(host, first.commission_id, "done")

    await wait_status(host, second.commission_id, "failed")
    # Until its session has been released on the host: that is where the
    # notes of a commission that is not queued would be dropped.
    await wait_until(lambda: second.commission_id not in host.task_agents._sessions, what="the session being released")
    await host.task_agents.settle()

    # Kept for when it is taken up again, as when the quota ran out before
    # anything was started.
    assert untold(host, second.commission_id) == ["skip the drafts"]


async def test_the_sentence_a_start_was_given_stays_when_the_quota_is_used_up(hosts, tmp_path):
    # Taken up again with the user's answer, and the quota is used up: the
    # answer is kept for the next time, not only recorded in the ledger.
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    paid = [False, True]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")

    # Not delivered: the start it took was given up.
    assert await host.task_agents.tell(commission.id, "the photos are on drive E:") is False
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    await host.task_agents.settle()
    assert untold(host, commission.id) == ["the photos are on drive E:"]

    assert await host.task_agents.tell(commission.id, "try again") is True
    await wait_status(host, commission.id, "done", timeout=10)
    sent = " | ".join(str(message.get("content")) for message in llm.requests[0])
    # In the order they were said: the kept answer before the newer sentence.
    assert sent.index("the photos are on drive E:") < sent.index("try again")


async def test_a_start_given_up_for_the_quota_keeps_its_place_until_its_session_is_closed(hosts, tmp_path):
    # The user takes the failed commission up again while its old session is
    # still closing. The new session waits for the old one to go; the old
    # one's close must not release it.
    paid = [True, False, True]
    pick = lambda spec: ScriptedLLM([[say("done"), finish()]])  # noqa: E731
    host = _host(hosts, tmp_path, pick)

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    warm = await _dispatch(host, "warm up")
    await wait_status(host, warm.commission_id, "done")
    # Its session closed and released before the close is replaced: done is
    # written before the close is asked for.
    await wait_until(lambda: warm.commission_id not in host.task_agents._sessions, what="the warm-up session leaving")
    runtime = host.task_agents._builtin_runtime
    close = runtime.close
    release = asyncio.Event()

    async def slow_close(session_id: str) -> None:
        await release.wait()
        await close(session_id)

    runtime.close = slow_close
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "failed")
    # Taken up again while the old session is still closing.
    told = asyncio.ensure_future(host.task_agents.tell(first.commission_id, "try again"))
    await asyncio.sleep(0.05)
    release.set()
    assert await told is True

    await wait_status(host, first.commission_id, "done", timeout=10)


async def test_a_closing_session_whose_runtime_went_away_is_released(hosts, tmp_path):
    # Given up for the quota, its session waits for its close; the runtime
    # process exits before answering, which ends the session with an error.
    paid = [True, False, True]
    answers = asyncio.Event()
    answers.set()
    # (Two replies: what is said to it while it is at the first is its next turn.)
    pick = lambda spec: ScriptedLLM([[answers.wait, say("done"), finish()], [say("done"), finish()]])  # noqa: E731
    host = _host(hosts, tmp_path, pick)

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    warm = await _dispatch(host, "warm up")
    await wait_status(host, warm.commission_id, "done")
    # Its session closed and released before the close is replaced: done is
    # written before the close is asked for.
    await wait_until(lambda: warm.commission_id not in host.task_agents._sessions, what="the warm-up session leaving")
    runtime = host.task_agents._builtin_runtime
    close = runtime.close
    closes: list[str] = []

    async def unanswered_close(session_id: str) -> None:
        closes.append(session_id)

    runtime.close = unanswered_close
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "failed")
    await wait_until(lambda: closes == [first.commission_id], what="the close being asked for")
    await to_be_said(host, first.commission_id, "skip the drafts")
    # Gone from the runtime as with its process (the in-process runtime
    # stands in for it), without a word, and before the host hears of it:
    # the note takes the commission up again as soon as it does, and a
    # close that came after that would end the session opened for it.
    runtime.core._sessions[first.commission_id]._emit_sink = lambda _event: None
    runtime.close = close
    await close(first.commission_id)
    assert first.commission_id in host.task_agents._sessions
    # Taken up again by the note, it is still at it when more is said to it.
    answers.clear()

    await host.task_agents._handle(
        {"type": "ended", "session_id": first.commission_id, "reason": "error", "error": "the runtime process exited"}
    )

    assert first.commission_id not in host.task_agents._sessions
    assert untold(host, first.commission_id) == ["skip the drafts"]
    await host.task_agents.settle()
    assert await host.task_agents.tell(first.commission_id, "try again") is True
    answers.set()
    await wait_status(host, first.commission_id, "done", timeout=10)


async def test_a_closing_session_that_ends_with_an_ordinary_error_waits_for_its_close(hosts, tmp_path):
    # A run can end with an error while its session is closing; the close's
    # own end follows. Releasing on the error would let that end release a
    # session the user started again meanwhile.
    pick = lambda spec: ScriptedLLM([[say("done"), finish()]])  # noqa: E731
    host = _host(hosts, tmp_path, pick)
    paid = [True, False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    warm = await _dispatch(host, "warm up")
    await wait_status(host, warm.commission_id, "done")
    # Its session closed and released before the close is replaced: done is
    # written before the close is asked for.
    await wait_until(lambda: warm.commission_id not in host.task_agents._sessions, what="the warm-up session leaving")
    runtime = host.task_agents._builtin_runtime
    close = runtime.close

    close_requested = asyncio.Event()

    async def unanswered_close(session_id: str) -> None:
        close_requested.set()

    runtime.close = unanswered_close
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "failed")
    # Failed is written before the close is asked for; the session is
    # closing only from then on.
    await wait_until(close_requested.is_set, what="the close being asked for")

    await host.task_agents._handle(
        {"type": "ended", "session_id": first.commission_id, "reason": "error", "error": "the model failed"}
    )

    # Still waiting for its close.
    assert first.commission_id in host.task_agents._sessions
    runtime.close = close
    await close(first.commission_id)
    await wait_until(lambda: first.commission_id not in host.task_agents._sessions, what="the close's own end")



@pytest.mark.parametrize("how", ["reports", "raises"])
async def test_what_a_quota_failure_kept_survives_a_start_that_cannot_open_its_session(hosts, tmp_path, how):
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")
    assert await host.task_agents.tell(commission.id, "the photos are on drive E:") is False
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    runtime = host.task_agents._builtin_runtime
    start = runtime.start

    async def broken_start(spec: Any) -> None:
        if how == "raises":
            raise RuntimeError("the runtime process could not be created")
        # What the process runtime does: the start returns, and an error
        # event for the start follows.
        await host.task_agents._handle(
            {"type": "error", "session_id": spec.session_id, "command": "start", "message": "could not open"}
        )

    runtime.start = broken_start
    assert await host.task_agents.tell(commission.id, "try again") is False
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the failed start being given up")

    # Kept for the start after this one with what this one was given, in
    # the order they came.
    assert untold(host, commission.id) == ["the photos are on drive E:", "try again"]
    runtime.start = start
    assert await host.task_agents.tell(commission.id, "once more") is True
    await wait_status(host, commission.id, "done", timeout=10)
    sent = " | ".join(str(message.get("content")) for message in llm.requests[0])
    assert sent.index("the photos are on drive E:") < sent.index("try again") < sent.index("once more")




async def _kept_after_a_quota_failure(host: Any) -> Any:
    """File a blocked commission, take it up with the user's answer, and let the quota fail it."""
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")
    assert await host.task_agents.tell(commission.id, "the photos are on drive E:") is False
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    assert untold(host, commission.id) == ["the photos are on drive E:"]
    return commission


async def test_kept_text_survives_a_start_the_runtime_gives_up_after_the_prompt_was_written(hosts, tmp_path):
    # Writing the prompt is not the session taking it: the runtime process can
    # still answer the start with an error (it went away before confirming).
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    runtime = host.task_agents._builtin_runtime
    prompt = runtime.prompt

    async def prompt_then_gone(session_id: str, text: str, **_options: Any) -> None:
        async def later() -> None:
            # After the prompt was written: the start's own answer, then the
            # process going away before the start was confirmed.
            await asyncio.sleep(0.01)
            await host.task_agents._handle({"type": "started", "session_id": session_id})
            await host.task_agents._handle(
                {"type": "error", "session_id": session_id, "command": "start", "message": "the runtime process exited"}
            )

        asyncio.get_running_loop().create_task(later())

    runtime.prompt = prompt_then_gone
    await host.task_agents.tell(commission.id, "try again")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    runtime.prompt = prompt

    assert untold(host, commission.id) == ["the photos are on drive E:", "try again"]



async def test_kept_text_reaches_the_model_once_after_a_run_that_failed_on_its_first_request(hosts, tmp_path):
    # The run takes its prompt into the transcript before the model fails
    # (a 500, a 429, the network); the next start goes on from it.
    async def failing_model() -> None:
        raise RuntimeError("the model failed")

    llm = ScriptedLLM([[failing_model], [say("done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)

    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    assert untold(host, commission.id) == []

    await host.task_agents.tell(commission.id, "once more")
    await wait_until(lambda: len(llm.requests) == 2, what="the next run's model request")

    said = [message["content"] for message in llm.requests[-1] if message["role"] == "user"]
    assert sum("the photos are on drive E:" in text for text in said) == 1
    assert any("once more" in text for text in said)


async def test_kept_text_survives_the_runtime_going_away_before_the_prompt_was_sent(hosts, tmp_path):
    # The runtime process exits after the start was answered and before the
    # prompt went out (here while the first request is being counted): the
    # run ends with an error, and nothing reached the transcript.
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        if paid:
            return paid.pop(0)
        await host.task_agents._handle(
            {"type": "ended", "session_id": commission_id, "reason": "error", "error": "the runtime process exited"}
        )
        return True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)

    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")

    assert untold(host, commission.id) == ["the photos are on drive E:", "try again"]
    # Nothing of the work was taken: she is told it did not start, not that it stopped partway.
    assert (await host.ledger.get(commission.id)).status_reason == "the runtime process exited"
    report = (await outbox(host, "task_result"))[-1]
    told, shown = _failed("start", "en", "the runtime process exited")
    assert (report.payload["summary"], report.payload["text"]) == (told, shown)


async def test_what_is_passed_on_while_a_run_that_ended_before_its_prompt_is_failed_comes_after_it(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        if paid:
            return paid.pop(0)
        await host.task_agents._handle(
            {"type": "ended", "session_id": commission_id, "reason": "error", "error": "the runtime process exited"}
        )
        return True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    fail = host.task_agents._fail

    async def fail_with_a_word_meanwhile(commission_id: str, reason: str, **said: Any) -> None:
        await host.task_agents.tell(commission_id, "and drive F: too")
        await fail(commission_id, reason, **said)

    host.task_agents._fail = fail_with_a_word_meanwhile
    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    host.task_agents._fail = fail

    assert untold(host, commission.id) == [
        "the photos are on drive E:",
        "try again",
        "and drive F: too",
    ]


async def test_what_a_failed_first_start_held_reaches_a_start_taken_up_while_the_failure_is_written(hosts, tmp_path):
    # The first start of a commission gives its place back before its failure
    # is written; the user's next words then take the commission up again
    # while that is under way. What the failed start held must be kept by then.
    llm = ScriptedLLM([[say("done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    commission = await _filed(host, "sort the photos")
    await to_be_said(host, commission.id, "the photos are on drive E:")
    model_config = host.task_agents._model_config
    fail = host.task_agents._fail

    async def no_model_once() -> dict[str, Any]:
        host.task_agents._model_config = model_config
        raise RuntimeError("no model is configured for task agents")

    async def fail_then_spoken_to(commission_id: str, reason: str, **said: Any) -> None:
        host.task_agents._fail = fail
        await fail(commission_id, reason, **said)
        await host.task_agents.tell(commission_id, "once more")
        await wait_until(lambda: len(llm.requests) == 1, what="the next start's model request")

    host.task_agents._model_config = no_model_once
    host.task_agents._fail = fail_then_spoken_to
    await host.task_agents.submit(commission)
    await wait_status(host, commission.id, "done", timeout=10)

    sent = " | ".join(str(message.get("content")) for message in llm.requests[0])
    assert sent.index("the photos are on drive E:") < sent.index("once more")


async def test_the_sentence_of_a_start_that_fails_while_it_is_set_up_is_kept(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    model_config = host.task_agents._model_config

    async def no_model() -> dict[str, Any]:
        return {}

    host.task_agents._model_config = no_model
    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    host.task_agents._model_config = model_config

    assert untold(host, commission.id) == ["the photos are on drive E:", "try again"]


async def test_what_was_passed_on_while_a_start_was_set_up_is_kept_when_its_prompt_is_refused_later(hosts, tmp_path):
    # The process runtime answers a prompt it refuses with an event that comes
    # after the prompt call returned, by when what came meanwhile was steered.
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    runtime = host.task_agents._builtin_runtime
    start, prompt, steer = runtime.start, runtime.prompt, runtime.steer
    steered: list[str] = []
    steered_event = asyncio.Event()
    later_tasks: list[asyncio.Task[None]] = []
    serials: dict[str, Any] = {}
    sessions: list[Any] = []

    async def start_with_a_note(spec: Any) -> None:
        await start(spec)
        await host.task_agents.tell(spec.session_id, "and drive F: too")

    async def refused_later(session_id: str, text: str, **options: Any) -> None:
        serials["prompt"] = options["serial"]
        sessions.append(host.task_agents._sessions[commission.id])

        async def later() -> None:
            # Wait deterministically until the note queued during setup has
            # been steered, rather than relying on a wall-clock sleep.
            await asyncio.wait_for(steered_event.wait(), 10)
            # Refused by the number it was sent under, as a runtime says it.
            await host.task_agents._handle(
                {
                    "type": "error",
                    "session_id": session_id,
                    "command": "prompt",
                    "message": "a run is under way",
                    "serial": options["serial"],
                }
            )

        later_tasks.append(asyncio.get_running_loop().create_task(later()))

    async def record_steer(session_id: str, text: str, **options: Any) -> None:
        serials["steer"] = options["serial"]
        steered.append(text)
        steered_event.set()

    runtime.start, runtime.prompt, runtime.steer = start_with_a_note, refused_later, record_steer
    try:
        await host.task_agents.tell(commission.id, "try again")
        await wait_status(host, commission.id, "failed")
        await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
        await asyncio.gather(*later_tasks)
    finally:
        for task in later_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*later_tasks, return_exceptions=True)
        runtime.start, runtime.prompt, runtime.steer = start, prompt, steer

    assert steered == ["and drive F: too"]
    # The opening text is out of the count, and the note sent after it is the first now.
    [session] = sessions
    assert may_be_refused(session) == {serials["steer"]: 1} and session.sent == 1
    assert untold(host, commission.id) == [
        "the photos are on drive E:",
        "try again",
        "and drive F: too",
    ]


async def test_kept_text_survives_a_prompt_the_runtime_refuses(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    runtime = host.task_agents._builtin_runtime
    prompt = runtime.prompt

    async def refused(session_id: str, text: str, **_options: Any) -> None:
        await host.task_agents._handle(
            {"type": "error", "session_id": session_id, "command": "prompt", "message": "a run is under way"}
        )

    runtime.prompt = refused
    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    runtime.prompt = prompt

    assert untold(host, commission.id) == ["the photos are on drive E:", "try again"]


async def test_a_start_that_fails_after_its_commission_was_stopped_keeps_nothing(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)
    runtime = host.task_agents._builtin_runtime
    start = runtime.start

    async def stopped_then_failed(spec: Any) -> None:
        await host.ledger.transition(spec.session_id, "cancelled", reason="test")
        await host.task_agents.abort(spec.session_id)
        await host.task_agents._handle(
            {"type": "error", "session_id": spec.session_id, "command": "start", "message": "could not open"}
        )

    runtime.start = stopped_then_failed
    await host.task_agents.tell(commission.id, "try again")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")
    runtime.start = start

    assert untold(host, commission.id) == []


async def test_kept_text_is_not_kept_again_once_the_session_was_at_work_on_it(hosts, tmp_path):
    async def failing_model() -> None:
        raise RuntimeError("the model failed")

    # The run says something, then fails: what it was given had been taken.
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("looking"), failing_model]]))
    paid = [False]

    async def meter(commission_id: str) -> bool:
        return paid.pop(0) if paid else True

    host.task_agents._meter = meter
    commission = await _kept_after_a_quota_failure(host)

    await host.task_agents.tell(commission.id, "try again")
    await wait_status(host, commission.id, "failed")
    await host.task_agents.settle()

    assert "the photos are on drive E:" not in untold(host, commission.id)


async def test_what_is_passed_on_while_a_quota_failure_is_written_comes_before_the_next_sentence(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("done"), finish()]]))

    async def meter(commission_id: str) -> bool:
        return False

    host.task_agents._meter = meter
    fail = host.task_agents._fail

    async def fail_while_told(commission_id: str, reason: str, **said: Any) -> None:
        # The user adds something while the failure is being written.
        await to_be_said(host, commission_id, "and skip the drafts")
        await fail(commission_id, reason, **said)

    host.task_agents._fail = fail_while_told
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")
    assert await host.task_agents.tell(commission.id, "the photos are on drive E:") is False
    await wait_status(host, commission.id, "failed")
    await wait_until(lambda: commission.id not in host.task_agents._sessions, what="the session being released")

    assert untold(host, commission.id) == ["the photos are on drive E:", "and skip the drafts"]


async def test_an_untaken_answer_ends_as_failed_when_shutting_down_begins_while_it_goes_back(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    runtime = host.task_agents._builtin_runtime
    prompt = runtime.prompt

    async def lost(session_id: str, text: str, **_options: Any) -> None:
        return None

    runtime.prompt = lost
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True
    runtime.prompt = prompt
    transition = host.ledger.transition
    shutting: list[asyncio.Task[Any]] = []

    async def transition_then_shut_down(commission_id: str, status: str, **fields: Any) -> Any:
        moved = await transition(commission_id, status, **fields)
        if status == "queued":
            # Shutting down begins while the status is being written.
            shutting.append(asyncio.ensure_future(host.task_agents.shutdown()))
            await asyncio.sleep(0)
        return moved

    host.ledger.transition = transition_then_shut_down
    await runtime.close(receipt.commission_id)
    await wait_until(lambda: bool(shutting), what="shutting down to begin")
    await asyncio.gather(*shutting)
    await host.task_agents.settle()

    ended = await wait_status(host, receipt.commission_id, "failed")
    assert ended.status_reason == "the host was shut down"
    # And it is told the answer once it is taken up again.
    assert [row.text for row in await host.ledger.to_tell_waiting(receipt.commission_id)] == ["the photos are in D:/Camera"]


async def test_a_refused_wake_up_hands_over_the_kept_answer(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    session = host.task_agents._sessions[receipt.commission_id]
    session.run_ended = False
    was_sent(session, session.sent + 1)
    assert await host.answer(receipt.commission_id, "the photos are in D:/Camera") is True

    # The runtime refuses the steer that was to wake it: no run starts.
    refusal = {"type": "error", "command": "steer", "message": "refused"}
    await host.task_agents._on_error(session, refusal, host.task_agents._text_refused(session, refusal))

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"


async def test_two_sentences_at_once_for_a_commission_with_no_place_are_queued_together(hosts, tmp_path):
    release, wait = _gate()
    scripts = {
        "sort the photos": ScriptedLLM([[wait, say("photos sorted"), finish()]]),
        "back up the notes": ScriptedLLM([[say("notes backed up"), finish()]]),
    }

    pick = scripts_by_commission(scripts)

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _filed(host, "back up the notes")
    await host.ledger.transition(second.id, "working", reason="test")
    await host.ledger.transition(second.id, "blocked", reason="test")

    told = await asyncio.gather(
        host.task_agents.tell(second.id, "put it on drive E:"),
        host.task_agents.tell(second.id, "and skip the drafts"),
    )

    assert told == [True, True]
    assert host.task_agents.queued == [second.id]
    release.set()
    await wait_status(host, second.id, "done")
    sent = " | ".join(str(message.get("content")) for message in scripts["back up the notes"].requests[0])
    assert "put it on drive E:" in sent
    assert "and skip the drafts" in sent


async def test_an_answer_after_the_idle_session_was_closed_takes_it_up_again(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    commission_id = await _waiting_and_closed(host, "sort the photos")

    assert await host.answer(commission_id, "the photos are in D:/Camera") is True

    done = await wait_status(host, commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    # Taken up where its transcript ends: the report that asked is still there.
    assert "Which folder holds the photos?" in json.dumps(llm.requests[1], ensure_ascii=False)
    assert {"role": "user", "content": "the photos are in D:/Camera"} in llm.requests[1]
    (_first, again) = await _events(host, commission_id, "started")
    assert again.payload["resumed"] is True


async def test_a_session_answer_outlives_the_idle_session_being_closed(hosts, tmp_path):
    # "For this session" lasts the whole commission (owner, 2026-11-13): the
    # idle runtime closing the session and the commission being taken up
    # again in a new one keeps what the user allowed.
    looked = asyncio.Event()
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            # (Not before the test looked: it would be done, and its session gone, between two looks of the wait below.)
            [looked.wait, *_report("ready", "sorted D:/Camera")],
        ]
    )
    host = _host(hosts, tmp_path, llm)

    async def asker(commission_id: str, ask: Any) -> str:
        return "session"

    host.permissions.set_asker(asker)
    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    assert (await host.permissions.check(receipt.commission_id, "run_command")).allow
    commission_id = await _waiting_and_closed_after_dispatch(host, receipt.commission_id)
    assert host.permissions.session_grants(commission_id) == {("run_command", None)}

    assert await host.answer(commission_id, "the photos are in D:/Camera") is True
    await wait_until(lambda: commission_id in host.task_agents.running, what="the new session")
    assert host.permissions.session_grants(commission_id) == {("run_command", None)}

    looked.set()
    await wait_status(host, commission_id, "done")
    # Done: gone.
    assert host.permissions.session_grants(commission_id) == frozenset()


async def test_taking_up_again_outlives_a_caller_cancelled_meanwhile(hosts, tmp_path):
    entered, release, model = _slow_model()
    host = _host(hosts, tmp_path, lambda spec: ScriptedLLM([[say("photos sorted"), finish()]]), task_agent_model=model)
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")

    telling = asyncio.ensure_future(host.task_agents.tell(commission.id, "the drive is E: now"))
    await asyncio.wait_for(entered.wait(), 5)
    # Whoever passed it on goes away (a dispatch cancelled by a shutdown, say)
    # while the session is being set up; the start goes on regardless.
    telling.cancel()
    await asyncio.gather(telling, return_exceptions=True)
    release.set()

    await wait_status(host, commission.id, "done", timeout=5)


async def test_a_second_sentence_while_taking_up_again_goes_along_with_that_start(hosts, tmp_path):
    entered, release, model = _slow_model()
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm, task_agent_model=model)
    commission = await _filed(host, "sort the photos")
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")

    first = asyncio.ensure_future(host.task_agents.tell(commission.id, "the drive is E: now"))
    await asyncio.wait_for(entered.wait(), 5)
    # Still blocked while its session is set up; a second sentence arrives.
    assert await host.task_agents.tell(commission.id, "and skip the screenshots") is True
    assert host.task_agents.queued == []
    release.set()
    assert await first is True

    await wait_status(host, commission.id, "done", timeout=5)
    sent = " | ".join(str(message.get("content")) for message in llm.requests[0])
    assert "the drive is E: now" in sent
    assert "and skip the screenshots" in sent


async def test_an_answer_told_after_the_idle_session_was_closed_waits_for_a_place(hosts, tmp_path):
    release, wait = _gate()
    scripts = {
        "sort the photos": ScriptedLLM(
            [_report("waiting", "Which folder holds the photos?"), _report("ready", "sorted D:/Camera")]
        ),
        "back up the notes": ScriptedLLM([[wait, say("notes backed up"), finish()]]),
    }

    pick = scripts_by_commission(scripts)

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    commission_id = await _waiting_and_closed(host, "sort the photos")
    other = await _filed(host, "back up the notes")
    assert await host.task_agents.submit(other) is True
    await wait_status(host, other.id, "working")

    assert await host.task_agents.tell(commission_id, "the photos are in D:/Camera") is True
    assert (await host.ledger.get(commission_id)).status == "queued"
    assert host.task_agents.queued == [commission_id]

    release.set()
    done = await wait_status(host, commission_id, "done")
    assert done.result_summary == "sorted D:/Camera"
    assert {"role": "user", "content": "the photos are in D:/Camera"} in scripts["sort the photos"].requests[1]


async def test_answer_arriving_before_the_asking_run_has_ended_is_not_lost(hosts, tmp_path, monkeypatch):
    from nekopower.runtime.session import TaskAgentSession

    answered, after_call = asyncio.Event(), TaskAgentSession._after_tool_call

    async def once_answered(self: Any, *args: Any) -> Any:
        # The run ends after its report by itself, however long the ledger takes to put that down.
        await asyncio.wait_for(answered.wait(), 10)
        return await after_call(self, *args)

    monkeypatch.setattr(TaskAgentSession, "_after_tool_call", once_answered)
    llm = ScriptedLLM(
        [
            _report("waiting", "Which folder holds the photos?"),
            _report("ready", "sorted D:/Camera"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    handle_report = host.task_agents._on_report
    early: list[bool] = []

    async def answer_at_once(session: Any, event: dict[str, Any]) -> None:
        await handle_report(session, event)
        if event.get("status") == "waiting":
            # The report is being handled while its run is still winding down.
            running = host.task_agents._builtin_runtime.core._sessions[session.commission_id].running
            early.append(running and await host.task_agents.answer(session.commission_id, "it is D:/Camera"))
            answered.set()

    host.task_agents._on_report = answer_at_once

    receipt = await _dispatch(host, "sort the photos")

    done = await wait_status(host, receipt.commission_id, "done")
    assert early == [True]
    assert done.result_summary == "sorted D:/Camera"
    # The model got the answer with its next request, not one request later.
    assert len(llm.requests) == 2
    assert {"role": "user", "content": "it is D:/Camera"} in llm.requests[1]
    statuses = [event.payload["to"] for event in await _events(host, receipt.commission_id, "status")]
    assert statuses == ["working", "waiting_user", "working", "done"]


def _write_outside(tmp_path: Path, name: str = "outside.txt") -> list[Any]:
    return [call("write", {"file_path": str(tmp_path / name), "content": "hello"}), finish("tool_calls")]


async def test_permission_once_allows_the_request_and_asks_again_next_time(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _write_outside(tmp_path, "one.txt"),
            [call("write", {"file_path": str(tmp_path / "two.txt"), "content": "hi"}, "c2"), finish("tool_calls")],
            _report("ready", "written"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write two files outside the work folder")

    waiting = await wait_status(host, receipt.commission_id, "waiting_user")
    question = waiting.question()
    assert question["kind"] == "permission"
    assert question["category"] == "outside_write"
    assert question["options"] == ["always", "session", "once", "deny"]
    assert question["detail"]["path"] == str(tmp_path / "one.txt")
    assert not (tmp_path / "one.txt").exists()

    assert (await _dispatch(host, "yes, go ahead")).kind == "answered"
    await wait_until(lambda: (tmp_path / "one.txt").exists(), what="the first file")
    # The second write asks again.
    await wait_until(lambda: _waiting_for(host, receipt.commission_id, "two.txt"), what="the second question")
    assert not (tmp_path / "two.txt").exists()
    assert (await _dispatch(host, "yes")).kind == "answered"

    await wait_status(host, receipt.commission_id, "done")
    assert (tmp_path / "two.txt").read_text(encoding="utf-8") == "hi"
    assert await host.permission_store.mode("outside_write") == "first_ask"


async def _waiting_for(host: Any, commission_id: str, name: str) -> bool:
    commission = await host.ledger.get(commission_id)
    question = commission.question() if commission else None
    return bool(question and commission.status == "waiting_user" and name in str(question.get("detail")))


async def test_permission_always_is_remembered(hosts, tmp_path):
    llm = ScriptedLLM(
        [
            _write_outside(tmp_path, "one.txt"),
            [call("write", {"file_path": str(tmp_path / "two.txt"), "content": "hi"}, "c2"), finish("tool_calls")],
            _report("ready", "written"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write two files outside the work folder")
    await wait_status(host, receipt.commission_id, "waiting_user")
    question = (await host.ledger.get(receipt.commission_id)).question()

    assert await host.answer(receipt.commission_id, "", choice="always", question_id=question["id"]) is True

    await wait_status(host, receipt.commission_id, "done")
    assert (tmp_path / "one.txt").exists() and (tmp_path / "two.txt").exists()
    assert await host.permission_store.mode("outside_write") == "allow"
    # Asked once: the second write was allowed by the remembered answer. (Its
    # question row is gone: never delivered here, and out of date once answered.)
    waits = [event for event in await _events(host, receipt.commission_id, "status") if event.payload["to"] == "waiting_user"]
    assert len(waits) == 1


async def test_a_typed_always_allows_the_one_request_and_says_the_buttons_do_more(hosts, tmp_path):
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS

    llm = ScriptedLLM(
        [
            _write_outside(tmp_path, "one.txt"),
            [call("write", {"file_path": str(tmp_path / "two.txt"), "content": "hi"}, "c2"), finish("tool_calls")],
            _report("ready", "written"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write two files outside the work folder")
    await wait_status(host, receipt.commission_id, "waiting_user")

    # Read from the words as "always" (the fake reads it so), it allows this one write:
    # nothing in the settings changes, and the second write asks again.
    typed = await _dispatch(host, "always, from now on")
    assert (typed.kind, typed.narrowed) == ("answered", True)
    assert typed.text("en").endswith(RECEIPT_TEXTS["en"]["narrowed"])
    await wait_until(lambda: (tmp_path / "one.txt").exists(), what="the first file")
    await wait_until(lambda: _waiting_for(host, receipt.commission_id, "two.txt"), what="the second question")
    assert not (tmp_path / "two.txt").exists()
    assert await host.permission_store.mode("outside_write") == "first_ask"
    # So for "session".
    said = await _dispatch(host, "for this session")
    assert (said.kind, said.narrowed) == ("answered", True)
    await wait_status(host, receipt.commission_id, "done")
    assert await host.permission_store.mode("outside_write") == "first_ask"
    assert (tmp_path / "two.txt").read_text(encoding="utf-8") == "hi"


async def test_permission_denied_is_told_to_the_task_agent(hosts, tmp_path):
    llm = ScriptedLLM([_write_outside(tmp_path), _report("blocked", "not allowed to write there")])
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write a file outside the work folder")
    await wait_status(host, receipt.commission_id, "waiting_user")

    assert (await _dispatch(host, "no")).kind == "answered"

    await wait_status(host, receipt.commission_id, "blocked")
    assert not (tmp_path / "outside.txt").exists()
    assert "permission denied: the user declined" in llm.requests[1][-1]["content"]

    from nekopower.host import call_audit

    rows = await host.ledger.run(
        lambda db: call_audit.read_trace(db, receipt.commission_id, now=host.ledger._clock())
    )
    action, = [row for row in rows if row["kind"] == "runtime"]
    assert (action["target"], action["status"], action["parent_call_id"]) == (
        "write", "denied", receipt.commission_id,
    )
    commission = await host.ledger.get(receipt.commission_id)
    assert commission.session_id and action["session_id"] == commission.session_id
    assert len(action["scope_ref"]) == 64
    assert "outside.txt" not in str(action) and str(tmp_path) not in str(action)


async def test_an_answer_that_says_neither_yes_nor_no_keeps_waiting(hosts, tmp_path):
    llm = ScriptedLLM([_write_outside(tmp_path), _report("ready", "written")])
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write a file outside the work folder")
    await wait_status(host, receipt.commission_id, "waiting_user")

    unclear = await _dispatch(host, "answer: hmm, what is it for")

    assert unclear.kind == "unclear_answer"
    assert (await host.ledger.get(receipt.commission_id)).status == "waiting_user"
    assert not (tmp_path / "outside.txt").exists()
    await host.abort(receipt.commission_id)


async def test_what_is_said_while_its_answer_cannot_be_read_is_a_request_and_the_question_still_waits(hosts, tmp_path):
    scripts = {
        "outside the work folder": ScriptedLLM([_write_outside(tmp_path), _report("ready", "written")]),
        "yes, do it": ScriptedLLM([_report("ready", "nothing to do")]),
    }
    decisions = FakeDecisionLLM()
    decisions.under_way = [RuntimeError("the small model is down")]
    host = _host(hosts, tmp_path, scripts_by_commission(scripts), decision_llm=decisions)
    receipt = await _dispatch(host, "write a file outside the work folder")
    question = (await wait_status(host, receipt.commission_id, "waiting_user")).question()

    said = await _dispatch(host, "yes, do it")

    # Not read, so no answer, and nothing is allowed: a request of its own, and the question still waits.
    # She is told it could not be told.
    assert said.kind == "accepted" and said.commission_id != receipt.commission_id
    from config.prompts.prompts_nekopower_brain import RECEIPT_TEXTS

    assert said.text("en").endswith(RECEIPT_TEXTS["en"]["unread"])
    still = await host.ledger.get(receipt.commission_id)
    assert (still.status, still.question()["id"]) == ("waiting_user", question["id"])
    assert not (tmp_path / "outside.txt").exists()
    # Read again once the model answers: the choice it read off the words is what the question gets.
    decisions.under_way = []
    answered = await _dispatch(host, "yes")
    assert answered.kind == "answered" and not answered.unread
    await wait_status(host, receipt.commission_id, "done")
    assert (tmp_path / "outside.txt").read_text() == "hello"
    await host.abort(said.commission_id)


async def test_forbidden_category_is_refused_without_asking(hosts, tmp_path):
    llm = ScriptedLLM([_write_outside(tmp_path), _report("blocked", "writing there is forbidden")])
    host = _host(hosts, tmp_path, llm)
    await host.permission_store.set_mode("outside_write", "deny")

    receipt = await _dispatch(host, "write a file outside the work folder")

    await wait_status(host, receipt.commission_id, "blocked")
    assert "the permission settings forbid this" in llm.requests[1][-1]["content"]
    assert await outbox(host, "question") == []
    statuses = [event.payload["to"] for event in await _events(host, receipt.commission_id, "status")]
    assert "waiting_user" not in statuses


async def test_stopping_while_it_waits_for_an_answer(hosts, tmp_path):
    llm = ScriptedLLM([_write_outside(tmp_path), _report("ready", "written")])
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "write a file outside the work folder")
    await wait_status(host, receipt.commission_id, "waiting_user")

    await host.abort(receipt.commission_id)
    await wait_until(lambda: host.task_agents.running == [], what="the session being closed")
    await host.brain.settle()

    assert (await host.ledger.get(receipt.commission_id)).status == "cancelled"
    assert not (tmp_path / "outside.txt").exists()


# ---------------------------------------------------------------------------
# Lessons and feedback
# ---------------------------------------------------------------------------


def _note(category: str, title: str, content: str, call_id: str = "n1") -> list[Any]:
    arguments = {"title": title, "content": content, "category": category, "confidence": "verified"}
    return [call("note_lesson", arguments, call_id), finish("tool_calls")]


async def test_feedback_becomes_a_task_preference_after_the_second_time(hosts, tmp_path):
    feedback = ("Reports in bullet points", "The user wants results as short bullet points, not paragraphs")

    def pick(spec: Any) -> ScriptedLLM:
        return ScriptedLLM([_note("feedback", *feedback), _report("ready", "done")])

    host = _host(hosts, tmp_path, pick)

    first = await _dispatch(host, "summarise the meeting notes")
    await wait_status(host, first.commission_id, "done")
    (entry,) = await host.preferences.list()
    assert (entry.origin, entry.active, entry.observations) == ("inferred", False, 1)
    assert entry.source_commission == first.commission_id

    second = await _dispatch(host, "summarise the project plan")
    await wait_status(host, second.commission_id, "done")

    (entry,) = await host.preferences.list()
    assert (entry.origin, entry.active, entry.observations) == ("inferred", True, 2)
    # Not stored as a lesson: feedback belongs to the task preferences.
    assert await _events(host, first.commission_id, "lesson") == []
    assert len(await _events(host, first.commission_id, "feedback")) == 1


@pytest.mark.parametrize("category", ["lesson", "reflection", "reference", "progress"])
async def test_other_lessons_go_to_the_task_agent_space(hosts, tmp_path, category):
    llm = ScriptedLLM([_note(category, "Photo dates", "EXIF dates are more reliable than file dates"), _report("ready", "done")])
    host = _host(hosts, tmp_path, llm)

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "done")

    (lesson,) = await _events(host, receipt.commission_id, "lesson")
    assert lesson.payload["category"] == category
    assert lesson.payload["title"] == "Photo dates"
    assert await host.preferences.list() == []
    assert "lesson submitted. kept in topic _general as photo-dates.md" in llm.requests[1][-1]["content"]
    (entry,) = await host.space.list_entries("_daily")
    assert (entry.title, entry.type, entry.sources) == ("Photo dates", category, (receipt.commission_id,))


async def test_lesson_sink_can_be_replaced(hosts, tmp_path):
    received: list[tuple[str, dict[str, Any]]] = []

    class Sink:
        async def submit(self, commission: Any, lesson: dict[str, Any]) -> str:
            received.append((commission.id, lesson))
            return "kept in the task agent space"

    llm = ScriptedLLM([_note("lesson", "Photo dates", "Use EXIF dates"), _report("ready", "done")])
    host = _host(hosts, tmp_path, llm, lessons=Sink())

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "done")

    assert received == [
        (receipt.commission_id, {"title": "Photo dates", "content": "Use EXIF dates", "category": "lesson", "scope": "project", "confidence": "verified", "evidence": []})
    ]


# ---------------------------------------------------------------------------
# Web search
# ---------------------------------------------------------------------------


class _SearchRunner:
    """Stands in for the plugin runner and records the entries it is asked to run."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_entry(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        data = {"results": [{"url": "https://example.com/weather", "title": "Weather"}]}
        return SimpleNamespace(success=True, data=data, error=None)


async def test_web_search_runs_the_search_plugin(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM())
    runner = _SearchRunner()
    host.task_agents._runner = runner
    commission = await _filed(host, "look up the weather")
    # As a session at work on the commission asks: a runtime names the session.
    await host.task_agents._give_session(commission)
    assert host.task_agents._take_place(commission.id)

    result = await host.task_agents._cb_web_search(commission.id, {"queries": ["weather tomorrow"]})

    assert result == {"results": [{"query": "weather tomorrow", "sources": [{"url": "https://example.com/weather", "title": "Weather"}]}]}
    assert [(call["plugin_id"], call["entry_id"], call["args"]) for call in runner.calls] == [
        ("web_search", "search", {"query": "weather tomorrow"})
    ]


@pytest.mark.parametrize("blocked_by", ["switch", "permission"])
async def test_web_search_obeys_the_plugin_switch_and_permission(hosts, tmp_path, blocked_by):
    llm = ScriptedLLM(
        [
            [call("web_search", {"queries": ["weather tomorrow"]}), finish("tool_calls")],
            _report("blocked", "cannot search"),
        ]
    )
    extra = {"plugins_enabled": lambda: False} if blocked_by == "switch" else {}
    host = _host(hosts, tmp_path, llm, **extra)
    if blocked_by == "permission":
        await host.permission_store.set_mode("plugin_entry", "deny")
    runner = _SearchRunner()
    host.task_agents._runner = runner

    receipt = await _dispatch(host, "look up the weather")

    await wait_status(host, receipt.commission_id, "blocked")
    assert runner.calls == []
    told = llm.requests[1][-1]["content"]
    expected = "plugins are switched off" if blocked_by == "switch" else "the permission settings forbid this"
    assert expected in told
    (denied,) = await _events(host, receipt.commission_id, "capability_denied")
    assert denied.payload["capability"] == "plugin:web_search:search"


# ---------------------------------------------------------------------------
# Passing things on, and taking a commission up again
# ---------------------------------------------------------------------------


async def test_addition_is_passed_on_to_the_running_task_agent(hosts, tmp_path):
    release, wait = _gate()
    llm = ScriptedLLM(
        [
            [call("todo_write", {"todos": []}), wait, finish("tool_calls")],
            _report("ready", "sorted by month"),
        ]
    )
    host = _host(hosts, tmp_path, llm)
    receipt = await _dispatch(host, "sort the photos in the downloads folder")
    await wait_status(host, receipt.commission_id, "working")
    await wait_until(lambda: len(llm.requests) == 1, what="the model request")

    told = await _dispatch(host, "also sort the photos by month")

    assert told.kind == "told"
    assert told.commission_id == receipt.commission_id
    assert len(await host.ledger.select()) == 1
    release.set()
    await wait_status(host, receipt.commission_id, "done")
    assert any(
        m.get("role") == "user"
        and str(m.get("content", "")).startswith("also sort the photos by month")
        and "<system-reminder>" in str(m.get("content", ""))
        for m in llm.requests[1]
    )


async def test_a_blocked_commission_is_taken_up_again_where_it_stopped(hosts, tmp_path):
    scripts = [
        ScriptedLLM([_report("blocked", "the camera drive is not connected")]),
        ScriptedLLM([_report("ready", "sorted after all")]),
    ]
    host = _host(hosts, tmp_path, lambda spec: scripts.pop(0))
    receipt = await _dispatch(host, "sort the photos on the camera drive")
    await wait_status(host, receipt.commission_id, "blocked")
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")

    told = await _dispatch(host, "also the camera drive photos are on E: now")

    assert told.kind == "told"
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted after all"
    started = await _events(host, receipt.commission_id, "started")
    assert [event.payload["resumed"] for event in started] == [False, True]
    assert len(await host.ledger.select()) == 1


async def test_addition_arriving_while_the_blocked_session_is_still_closing(hosts, tmp_path):
    scripts = [
        ScriptedLLM([_report("blocked", "the camera drive is not connected")]),
        ScriptedLLM([_report("ready", "sorted after all")]),
    ]
    host = _host(hosts, tmp_path, lambda spec: scripts.pop(0))
    handle_report = host.task_agents._on_report
    told: list[bool] = []

    async def tell_at_once(session: Any, event: dict[str, Any]) -> None:
        await handle_report(session, event)
        if event.get("status") == "blocked":
            # Its session is still there: neither ended nor released yet.
            assert session.commission_id in host.task_agents.running
            told.append(await host.task_agents.tell(session.commission_id, "the drive is E: now"))

    host.task_agents._on_report = tell_at_once

    receipt = await _dispatch(host, "sort the photos on the camera drive")

    done = await wait_status(host, receipt.commission_id, "done")
    assert told == [True]
    assert done.result_summary == "sorted after all"
    started = await _events(host, receipt.commission_id, "started")
    assert [event.payload["resumed"] for event in started] == [False, True]


async def test_addition_for_a_queued_commission_goes_along_when_it_starts(hosts, tmp_path):
    release, wait = _gate()
    scripts = {
        "sort the photos": ScriptedLLM([[wait, say("photos sorted"), finish()]]),
        "back up the notes": ScriptedLLM([[say("notes backed up"), finish()]]),
    }

    pick = scripts_by_commission(scripts)

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _dispatch(host, "back up the notes")
    await host.brain.settle()

    assert await host.tell(second.commission_id, "put the backup on drive E:") is True
    release.set()
    await wait_status(host, second.commission_id, "done")

    request = scripts["back up the notes"].requests[0]
    assert request[-1]["content"].startswith(f"Commission {second.commission_id}\nback up the notes\n")
    assert request[-1]["content"].endswith("\n\nput the backup on drive E:")


async def test_nothing_is_said_to_a_commission_while_the_end_of_its_run_writes_that_it_is_done(hosts, tmp_path):
    llm = ScriptedLLM([[say("photos sorted"), finish()], [say("and the drafts"), finish()]])
    host = _host(hosts, tmp_path, llm)
    manager = host.task_agents
    waiting: list[str] = []
    written = manager._landing_end_written

    async def recorded(commission_id: str) -> None:
        if commission_id in manager._landing_ends:
            waiting.append(commission_id)
        await written(commission_id)

    manager._landing_end_written = recorded
    transition = manager._reporter.transition
    saying: list[Any] = []

    async def as_more_is_said(commission_id: str, target: str, **kwargs: Any) -> Any:
        if target == "done" and not saying:
            # Its run ended with no closing report, and whether more was said to it was asked a
            # moment ago (``unless``); this is said before the write is through.
            saying.append(asyncio.ensure_future(manager.tell(commission_id, "and skip the drafts")))
            await wait_until(
                lambda: saying[0].done() or commission_id in waiting, timeout=5, what="what is said being through or waiting"
            )
        return await transition(commission_id, target, **kwargs)

    manager._reporter.transition = as_more_is_said
    receipt = await _dispatch(host, "sort the photos")
    done = await wait_status(host, receipt.commission_id, "done")
    told = await asyncio.wait_for(saying[0], 5)

    # Not passed on, so it is work of its own: steered in, it would start a run of a commission
    # that is done, in a session that is closed under it, and be lost with it.
    assert told is False and not any("and skip the drafts" in str(request) for request in llm.requests)
    assert done.result_summary == "photos sorted"
    assert await _events(host, receipt.commission_id, "told") == []
    assert manager._landing_ends == {} and manager._landing_holds == {}


async def test_what_is_said_to_a_commission_held_back_twice_at_once_waits_for_the_last_hold(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    # A landing holds it back, and the end of a run is written within that (``_end``'s ``hold``);
    # the first of them is through before the other.
    first = manager._nothing_more_said("c1")
    second = manager._nothing_more_said("c1")
    first.__enter__()
    second.__enter__()
    waits = asyncio.ensure_future(manager._landing_end_written("c1"))
    await asyncio.sleep(0)
    first.__exit__(None, None, None)
    await asyncio.sleep(0)

    assert not waits.done() and "c1" in manager._landing_ends
    second.__exit__(None, None, None)
    await asyncio.wait_for(waits, 5)
    assert manager._landing_ends == {} and manager._landing_holds == {}


# ---------------------------------------------------------------------------
# Task agents started by task agents
# ---------------------------------------------------------------------------


async def test_an_answer_while_a_child_result_keeps_the_parent_busy_waits_for_that_run(hosts, tmp_path):
    child_release, child_wait = _gate()
    parent_release, parent_wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the photos", "prompt": "Count the photos."}), finish("tool_calls")],
            _report("waiting", "Sort them by month or by place?"),
            # Woken by the child's result while it waits for the answer.
            [parent_wait, say("noted: 120 photos"), finish()],
            _report("ready", "sorted 120 photos by month"),
        ]
    )
    child = ScriptedLLM([[child_wait, say("120 photos"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "sort the photos")
    await wait_status(host, receipt.commission_id, "waiting_user")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the asking run ending")
    child_release.set()
    await wait_until(lambda: len(parent.requests) == 3, what="the child's result waking the parent")

    # The user answers while that run is still going.
    assert await host.answer(receipt.commission_id, "by month") is True
    parent_release.set()

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted 120 photos by month"
    assert {"role": "user", "content": "by month"} in parent.requests[3]


async def test_a_child_that_fails_for_the_host_tells_its_parent_the_reason_on_record(hosts, tmp_path):
    parent_release, parent_wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
            # Held until the child has failed, so its result is in the next request.
            [parent_wait, more("list_agents", {}, "c2"), finish("tool_calls")],
            _report("ready", "the count failed"),
        ]
    )
    child = ScriptedLLM([[say("3 files"), finish()]])
    lead: list[str] = []

    async def meter(commission_id: str) -> bool:
        # The parent's requests are counted; the child has nothing left.
        lead[:1] = lead[:1] or [commission_id]
        return commission_id == lead[0]

    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child, task_agent_meter=meter)

    receipt = await _dispatch(host, "tell me how many files are in the folder", lang="ja")

    await wait_until(lambda: _children(host, receipt.commission_id), what="the child task agent being filed")
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    await wait_status(host, sub.id, "failed")
    # The failure is on record before the parent is told: released only once
    # the result has gone to its session (sent there in the same step as it
    # is counted), so the parent's next request has it.
    parent_session = host.task_agents._sessions[receipt.commission_id]
    await wait_until(lambda: parent_session.sent >= 2, what="the child's result being sent to the parent")
    parent_release.set()
    await wait_status(host, receipt.commission_id, "done")
    # What a parent is told is not for the user: the reason as it is on record, untranslated.
    told = json.dumps(parent.requests[-1], ensure_ascii=False).replace("\\n", "\n")
    # (Framed by the host, as everything a task agent hands back is: indented between two marker lines.)
    assert "[child task agent agent-1 finished: failed]" in told
    assert "\n    the task agent's model ran out of quota\n" in told
    assert TASK_AGENT_FAILED_WHY["quota"] not in told
    # Only the commission she gave is reported to her.
    assert [report.payload["task_id"] for report in await outbox(host, "task_result")] == [receipt.commission_id]


async def test_child_task_agent_runs_under_its_parent_and_reports_back_to_it(hosts, tmp_path):
    parent = Parent(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files in the folder."}), finish("tool_calls")],
            [more("list_agents", {}, "c2"), finish("tool_calls")],
            _report("ready", "there are 3 files"),
        ],
        before=2,
    )
    child = ScriptedLLM([[say("3 files"), finish()]])
    specs: list[Any] = []

    def pick(spec: Any) -> ScriptedLLM:
        specs.append(spec)
        return parent if spec.top_level else child

    host = _host(hosts, tmp_path, pick)

    receipt = await _dispatch(host, "tell me how many files are in the folder")

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "there are 3 files"
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    assert (sub.source, sub.route, sub.name, sub.status) == ("task_agent", "task_agent", "agent-1", "done")
    assert (sub.title, sub.dispatch_text) == ("count the files", "Count the files in the folder.")
    assert sub.lanlan_name == "Lan"
    # The child got its part as its work and may not start task agents itself.
    child_spec = next(spec for spec in specs if not spec.top_level)
    assert sorted(child_spec.disabled_tools) == [
        "ask_session", "cron", "hand_over", "message_session", "plugins", "schedule_wake", "staff", "start_team",
        "subagent",
    ]
    assert child.requests[0][-1]["content"].startswith("Your part: count the files\nCount the files in the folder.")
    assert "another task agent" in child.requests[0][0]["content"]
    assert "You work for Lan" not in child.requests[0][0]["content"]
    # It has a session of its own, whose parent is the session of the one that started it.
    child_session = await host.ledger.get_session(sub.session_id)
    assert (child_session.id, child_session.kind, child_session.parent_id) == (sub.id, "child", receipt.commission_id)
    assert child_session.name.endswith("/agent-1")
    assert "subagent" not in [tool["function"]["name"] for tool in child.overrides[0].get("tools", [])]
    # Its result came back to the parent as a message, and the parent listed it.
    [handed_back] = [
        str(message["content"])
        for message in parent.requests[2]
        if message.get("role") == "user" and "child task agent agent-1 finished" in str(message.get("content"))
    ]
    # In a frame of the host's, every line of it indented: it is what a model wrote.
    # Both lines of the frame are in that one message, with the marker its opening names.
    import re

    marker = f"======== {re.search(r'marked ([0-9a-f]{16})', handed_back).group(1)} ========"
    opened, inside, after = handed_back.split(marker)
    assert opened.startswith("[child task agent agent-1 finished: completed] What it handed back is between")
    assert (inside, after) == ("\n    3 files\n", "")
    listing = next(message["content"] for message in parent.requests[2] if message.get("role") == "tool" and "lead" in str(message.get("content")))
    assert listing.startswith("lead [working]")
    assert "agent-1 [" in listing
    # Only the commission she gave is reported to her.
    reports = await outbox(host, "task_result")
    assert [report.payload["task_id"] for report in reports] == [receipt.commission_id]
    # And a query lists her commission, not its child task agent.
    view = await host.query("", lanlan_name="Lan", lang="en")
    assert [item.id for item in view.commissions] == [receipt.commission_id]


async def test_what_a_task_agent_hands_to_one_it_starts_reaches_it_whole(hosts, tmp_path):
    from config.nekopower_settings import TASK_AGENT_BRIEF_MAX_TOKENS
    from utils.tokenize import count_tokens

    steps = " ".join(f"Then check file number {index} against the list." for index in range(900))
    handed = f"Count the files in the folder. {steps} Last of all, answer with the word DONE."
    # Longer than what the opening message of one of her commissions is held to.
    assert count_tokens(handed) > 2 * TASK_AGENT_BRIEF_MAX_TOKENS
    parent = Parent(
        [
            [call("subagent", {"description": "count the files", "prompt": handed}), finish("tool_calls")],
            _report("ready", "counted"),
        ]
    )
    child = ScriptedLLM([[say("DONE"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "tell me how many files are in the folder")

    await wait_status(host, receipt.commission_id, "done")
    # All of it: it is all the other one is told of its part, and the task agent that wrote
    # it was told that the other was started.
    opening = child.requests[0][-1]["content"]
    assert opening.startswith(f"Your part: count the files\n{handed}")
    assert opening.endswith(REPLY_LANGUAGE_SENTENCE.replace("<<LANGUAGE>>", "English"))


@pytest.mark.parametrize("where", ["outside", "inside"])
async def test_child_task_agent_works_inside_its_parents_folder(hosts, tmp_path, where):
    outside = tmp_path / "elsewhere"
    cwd = str(outside) if where == "outside" else "part"
    parent = Parent(
        [
            [call("subagent", {"description": "count", "prompt": "Count the files.", "cwd": cwd}), finish("tool_calls")],
            _report("ready", "counted"),
        ]
    )
    child = ScriptedLLM([[say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "count the files")

    done = await wait_status(host, receipt.commission_id, "done")
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    if where == "outside":
        # Out of bounds: it works where its parent works, so writing elsewhere
        # is asked about just as it is for the parent.
        assert Path(sub.workdir) == Path(done.workdir)
        assert not outside.exists()
    else:
        assert Path(sub.workdir) == Path(done.workdir) / "part"
        assert Path(sub.workdir).is_dir()


async def test_child_task_agents_count_towards_the_limit(hosts, tmp_path):
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "part one", "prompt": "Do part one."}), finish("tool_calls")],
            _report("ready", "did both parts myself"),
        ]
    )
    child = ScriptedLLM([[say("part one done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child, max_task_agents=1)

    receipt = await _dispatch(host, "do the work in two parts")
    await wait_status(host, receipt.commission_id, "done")

    # The only place is the parent's. A child queued behind it would wait for
    # a place its parent keeps while waiting for the child, so it is refused
    # and the parent is told to do that part itself.
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    assert (sub.status, sub.status_reason) == ("failed", "no task agent place was free")
    assert host.task_agents.queued == []
    assert child.requests == []
    assert any("do this part yourself" in str(message.get("content")) for message in parent.requests[1])


async def test_no_child_task_agent_starts_for_a_parent_stopped_meanwhile(hosts, tmp_path, monkeypatch):
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "part one", "prompt": "Do part one."}), finish("tool_calls")],
            _report("ready", "done"),
        ]
    )
    child = ScriptedLLM([[say("part one done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    real_workdir = host.task_agents._child_workdir

    async def stopped_meanwhile(parent_commission: Any, cwd: Any) -> Any:
        # The parent is stopped while the child is being prepared, before
        # the child is filed: a stop sets the status first and then finds no
        # child to stop. (The rest of the stop waits for this very call.)
        await host.ledger.transition(parent_commission.id, "cancelled", reason="stopped by the user")
        return await real_workdir(parent_commission, cwd)

    monkeypatch.setattr(host.task_agents, "_child_workdir", stopped_meanwhile)
    receipt = await _dispatch(host, "do the work in two parts")
    await wait_until(lambda: _children(host, receipt.commission_id), what="the child task agent being filed")
    # The callback that filed it goes on to check the parent; it is not one of
    # the events ``settle`` waits for.
    await wait_until(lambda: _child_status(host, receipt.commission_id, "cancelled"), what="the child task agent being stopped")
    await host.brain.settle()
    await host.task_agents.settle()

    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    assert (sub.status, sub.status_reason) == ("cancelled", "its parent was stopped")
    assert child.requests == []


async def _child_status(host: Any, commission_id: str, status: str) -> bool:
    children = await host.ledger.select(parent_id=commission_id)
    return bool(children) and children[0].status == status


async def _children(host: Any, commission_id: str) -> bool:
    return bool(await host.ledger.select(parent_id=commission_id))


async def test_stopping_a_commission_stops_its_child_task_agents(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "part one", "prompt": "Do part one."}), finish("tool_calls")],
            # It ends its turn: what the task agent hands back would start its next one.
            [say("Part one has started."), finish()],
            _report("ready", "done"),
        ]
    )
    child = ScriptedLLM([[wait, say("part one done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    receipt = await _dispatch(host, "do the work in two parts")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)

    await host.abort(receipt.commission_id)

    # Stopped together with its parent, by the time the stop returns.
    stopped = await host.ledger.get(sub.id)
    assert (stopped.status, stopped.status_reason) == ("cancelled", "its parent was stopped")
    await wait_until(lambda: host.task_agents.running == [], what="both sessions being closed")
    release.set()
    await host.brain.settle()

    assert (await host.ledger.get(receipt.commission_id)).status == "cancelled"
    assert (await host.ledger.get(sub.id)).status == "cancelled"


async def test_a_task_agent_that_cannot_be_closed_does_not_keep_its_parent_open(hosts, tmp_path, monkeypatch):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "part one", "prompt": "Do part one."}), finish("tool_calls")],
            # It ends its turn: what the task agent hands back would start its next one.
            [say("Part one has started."), finish()],
            _report("ready", "done"),
        ]
    )
    child = ScriptedLLM([[wait, say("part one done"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    receipt = await _dispatch(host, "do the work in two parts")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    close = host.task_agents._close_session
    failing = {sub.id}

    async def close_session(session: Any) -> None:
        if session.commission_id in failing:
            failing.discard(session.commission_id)
            raise RuntimeError("the runtime did not answer")
        await close(session)

    monkeypatch.setattr(host.task_agents, "_close_session", close_session)

    # The child's session could not be closed, and the stop says so; both are stopped all the same,
    # and the parent's own session is closed all the same.
    with pytest.raises(RuntimeError, match="the runtime did not answer"):
        await host.abort(receipt.commission_id)
    assert [(await host.ledger.get(one)).status for one in (receipt.commission_id, sub.id)] == ["cancelled"] * 2
    await wait_until(lambda: receipt.commission_id not in host.task_agents.running, what="the parent's session being closed")

    # Stopped again: nothing fails any more.
    again = await host.abort(receipt.commission_id)

    assert (again.status, again.status_reason) == ("cancelled", "stopped")
    await wait_until(lambda: host.task_agents.running == [], what="both sessions being closed")
    release.set()
    await host.brain.settle()
    assert (await host.ledger.get(sub.id)).status_reason == "its parent was stopped"


async def test_stopping_again_reaches_the_task_agents_it_started_that_were_stopped_and_no_others(hosts, tmp_path, monkeypatch):
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    children: dict[str, str] = {}
    for status, path in (
        ("working", ["working"]),
        ("blocked", ["working", "blocked"]),
        ("cancelled", ["cancelled"]),
        ("done", ["working", "done"]),
        ("failed", ["working", "failed"]),
    ):
        child = await _filed(host, f"part {status}", parent_id=parent.id)
        for step in path:
            await host.ledger.transition(child.id, step, reason="test")
        children[child.id] = status
    await host.ledger.transition(parent.id, "cancelled", reason="test")
    stopped: list[str] = []
    abort = host.task_agents.abort

    async def recorded(commission_id: str) -> None:
        stopped.append(commission_id)
        await abort(commission_id)

    monkeypatch.setattr(host.task_agents, "abort", recorded)

    await host.task_agents.abort(parent.id)

    # Those under way are stopped with it, and those stopped already are looked at again (one
    # whose closing failed is closed so); those that ended otherwise are left as they are.
    assert sorted(children[one] for one in stopped[1:]) == ["blocked", "cancelled", "working"]
    after = {children[one.id]: one for one in await host.ledger.select(parent_id=parent.id)}
    assert {status: one.status for status, one in after.items()} == {
        "working": "cancelled", "blocked": "cancelled", "cancelled": "cancelled", "done": "done", "failed": "failed",
    }
    assert after["cancelled"].status_reason == "test"
    # Not even asked to be stopped: nothing goes on their record.
    for status in ("done", "failed"):
        assert await _events(host, after[status].id, "transition_refused") == []


async def test_a_task_agent_that_cannot_be_stopped_does_not_keep_the_others_going(hosts, tmp_path, monkeypatch):
    from nekopower.host.task_agents import _Session

    host = _host(hosts, tmp_path, ScriptedLLM([]))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    children = []
    for number in range(3):
        child = await _filed(host, f"part {number}", parent_id=parent.id)
        await host.ledger.transition(child.id, "working", reason="test")
        children.append(child.id)
    await host.ledger.transition(parent.id, "cancelled", reason="test")
    tried: list[str] = []
    abort = host.task_agents.abort
    failing: dict[str, str] = {}

    async def recorded(commission_id: str) -> None:
        tried.append(commission_id)
        if commission_id in failing:
            raise RuntimeError(failing[commission_id])
        await abort(commission_id)

    closed: list[str] = []

    async def close_session(session: Any) -> None:
        closed.append(session.commission_id)
        raise RuntimeError("the parent's runtime did not answer")

    monkeypatch.setattr(host.task_agents, "abort", recorded)
    monkeypatch.setattr(host.task_agents, "_close_session", close_session)
    # The parent's own session (no runtime of its own here), whose closing fails as well.
    host.task_agents._sessions[parent.id] = _Session(parent.id)
    assert not await host.task_agents.tell(parent.id, "also check the logs")
    order = [child.id for child in await host.ledger.select(parent_id=parent.id)]
    failing.update({order[0]: "the first one failed", order[1]: "the second one failed"})

    # Two children fail: the third is stopped all the same, and so is the parent itself (its session
    # is asked to close). The first failure is what is raised.
    with pytest.raises(RuntimeError, match="the first one failed"):
        await host.task_agents.abort(parent.id)

    assert tried[1:] == order
    assert (await host.ledger.get(order[2])).status == "cancelled"
    assert untold(host, parent.id) == []
    assert closed == [parent.id]
    # Only its own closing failing: that is raised.
    failing.clear()
    closed.clear()
    with pytest.raises(RuntimeError, match="the parent's runtime did not answer"):
        await host.task_agents.abort(parent.id)
    assert closed == [parent.id]
    del host.task_agents._sessions[parent.id]


async def test_a_stopped_task_agent_is_closed_again_though_the_ledger_cannot_be_written(hosts, tmp_path, monkeypatch):
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    stopped_child = await _filed(host, "part one", parent_id=parent.id)
    await host.ledger.transition(stopped_child.id, "cancelled", reason="test")
    working_child = await _filed(host, "part two", parent_id=parent.id)
    await host.ledger.transition(working_child.id, "working", reason="test")
    await host.ledger.transition(parent.id, "cancelled", reason="test")
    transition = host.task_agents._ledger.transition

    async def locked(commission_id: str, status: str, **kwargs: Any) -> Any:
        if commission_id in (stopped_child.id, working_child.id):
            raise RuntimeError("the ledger is locked")
        return await transition(commission_id, status, **kwargs)

    tried: list[str] = []
    abort = host.task_agents.abort

    async def recorded(commission_id: str) -> None:
        tried.append(commission_id)
        await abort(commission_id)

    monkeypatch.setattr(host.task_agents._ledger, "transition", locked)
    monkeypatch.setattr(host.task_agents, "abort", recorded)

    with pytest.raises(RuntimeError, match="the ledger is locked"):
        await host.task_agents.abort(parent.id)

    # The one stopped already is closed again, nothing being written for it; the one whose stop
    # could not be written is not closed (it is on record as at work), and the failure is raised.
    assert tried[1:] == [stopped_child.id]
    assert (await host.ledger.get(working_child.id)).status == "working"


async def test_a_stop_ends_the_commission_itself_though_what_it_started_cannot_be_read_and_spares_one_that_ended(
    hosts, tmp_path, monkeypatch
):
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    child = await _filed(host, "part one", parent_id=parent.id)
    await host.ledger.transition(child.id, "working", reason="test")
    # Read while it was at work, and done by the time its stop is written.
    seen_at_work = await host.ledger.get(child.id)
    await host.ledger.transition(child.id, "done", reason="test")
    await host.ledger.transition(parent.id, "cancelled", reason="test")
    select = host.task_agents._ledger.select
    unreadable = {"value": False}

    async def read(**criteria: Any) -> Any:
        if criteria.get("parent_id") == parent.id:
            if unreadable["value"]:
                raise RuntimeError("the ledger cannot be read")
            return [seen_at_work]
        return await select(**criteria)

    tried: list[str] = []
    abort = host.task_agents.abort

    async def recorded(commission_id: str) -> None:
        tried.append(commission_id)
        await abort(commission_id)

    monkeypatch.setattr(host.task_agents._ledger, "select", read)
    monkeypatch.setattr(host.task_agents, "abort", recorded)

    # The child ended (done) between being read and its stop: its stop is refused, and its
    # session is not closed.
    await host.task_agents.abort(parent.id)
    assert tried == [parent.id]
    assert (await host.ledger.get(child.id)).status == "done"
    # What it started cannot be read: the commission itself is ended all the same, and that is raised.
    unreadable["value"] = True
    with pytest.raises(RuntimeError, match="the ledger cannot be read"):
        await host.task_agents.abort(parent.id)
    assert untold(host, parent.id) == []


async def test_parent_is_not_done_while_a_task_agent_it_started_still_works(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files."}), finish("tool_calls")],
            # It ends its turn without waiting for the task agent it started.
            [say("Counting has started."), finish()],
            _report("ready", "there are 3 files"),
        ]
    )
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "tell me how many files are in the folder")
    await wait_until(lambda: len(parent.requests) == 2, what="the parent's second request")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the parent's run ending")

    # Its run is over, yet the commission is not: the result is still to come.
    assert (await host.ledger.get(receipt.commission_id)).status == "working"
    assert receipt.commission_id in host.task_agents.running
    assert await outbox(host, "task_result") == []

    release.set()
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "there are 3 files"
    # The task agent's result woke it up again.
    assert any("[child task agent agent-1 finished: completed]" in str(message.get("content")) for message in parent.requests[2])


async def test_a_result_takes_up_again_a_parent_whose_idle_session_was_closed(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files."}), finish("tool_calls")],
            [say("Counting has started."), finish()],
            _report("ready", "there are 3 files"),
        ]
    )
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)

    receipt = await _dispatch(host, "tell me how many files are in the folder")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the parent's run ending")
    # Idle while its task agent works, the parent's session is closed as an
    # idle runtime closes idle sessions.
    await host.task_agents._builtin_runtime.close(receipt.commission_id)
    await wait_until(lambda: receipt.commission_id not in host.task_agents.running, what="the parent released")
    assert (await host.ledger.get(receipt.commission_id)).status == "working"

    release.set()

    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "there are 3 files"
    # Taken up again where its transcript ends, with the result as its next work.
    resumed = json.dumps(parent.requests[2], ensure_ascii=False)
    assert "Counting has started." in resumed
    assert "[child task agent agent-1 finished: completed]" in resumed
    (_first, again) = await _events(host, receipt.commission_id, "started")
    assert again.payload["resumed"] is True


async def test_shutting_down_ends_a_parent_whose_idle_session_was_closed(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files."}), finish("tool_calls")],
            [say("Counting has started."), finish()],
        ]
    )
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    receipt = await _dispatch(host, "tell me how many files are in the folder")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the parent's run ending")
    await host.task_agents._builtin_runtime.close(receipt.commission_id)
    await wait_until(lambda: receipt.commission_id not in host.task_agents.running, what="the parent released")

    await host.task_agents.shutdown()
    release.set()

    # Under way and this host's, though it held no session: it ends with the rest.
    ended = await host.ledger.get(receipt.commission_id)
    assert (ended.status, ended.status_reason) == ("failed", "the host was shut down")


async def test_a_result_for_a_parent_back_at_work_while_it_was_looked_up_is_steered_to_it(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files."}), finish("tool_calls")],
            [say("Counting has started."), finish()],
            [say("noted"), finish()],
        ]
    )
    child = ScriptedLLM([[wait, say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    receipt = await _dispatch(host, "tell me how many files are in the folder")
    await wait_until(lambda: _child_working(host, receipt.commission_id), what="the child task agent working")
    await wait_until(lambda: _ended(host, receipt.commission_id), what="the parent's run ending")
    runtime = host.task_agents._builtin_runtime
    steered: list[str] = []
    steer = runtime.steer

    async def record(session_id: str, text: str, **options: Any) -> Any:
        steered.append(text)
        return await steer(session_id, text, **options)

    runtime.steer = record

    # As when the result found no session, and the parent came back while the ledger was read.
    await to_be_said(host, receipt.commission_id, "[an earlier result]", kind="child")
    assert await host.task_agents._say(receipt.commission_id)

    assert steered == ["[an earlier result]"]
    await wait_until(lambda: untold(host, receipt.commission_id) == [], what="it being taken")
    release.set()


@pytest.mark.parametrize("ledger", ["readable", "unreadable for a moment as the child is looked for"])
async def test_parent_does_not_wait_for_a_child_that_reported_blocked(hosts, tmp_path, monkeypatch, ledger):
    from nekopower.host.ledger import ACTIVE_STATUSES

    parent = Parent(
        [
            [call("subagent", {"description": "open the vault", "prompt": "Open the vault."}), finish("tool_calls")],
            # Told that the child is stuck, it ends with plain words rather than a closing report.
            [say("The vault stays shut; everything else is done."), finish()],
        ]
    )
    child = ScriptedLLM([_report("blocked", "the vault needs a key"), [say("waiting"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    select, act = host.ledger.select, host.task_agents._act_on_end
    ending: list[str] = []
    failed: list[int] = []
    the_parent: list[str] = []

    async def acting(session: Any, event: dict[str, Any]) -> None:
        ending.append(session.commission_id)
        try:
            await act(session, event)
        finally:
            ending.pop()

    async def unreadable_once(*args: Any, **asked: Any) -> Any:
        # What the parent started that is to end with it: read as the end of its run is acted
        # on, once its own end is written.
        if (
            ledger != "readable"
            and not failed
            and ending
            and the_parent == [ending[-1]] == [asked.get("parent_id")]
            and asked.get("statuses") == ACTIVE_STATUSES
        ):
            failed.append(1)
            raise OSError("the disk is busy")
        return await select(*args, **asked)

    monkeypatch.setattr(host.task_agents, "_act_on_end", acting)
    monkeypatch.setattr(host.ledger, "select", unreadable_once)

    receipt = await _dispatch(host, "tidy up and open the vault")
    the_parent.append(receipt.commission_id)

    # The blocked child has reported and produces nothing more, so the parent
    # is done rather than left working with its place held.
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "The vault stays shut; everything else is done."
    # With its parent finished, the blocked child is closed like any other
    # (right after the parent's status is written).
    await wait_until(lambda: _child_status(host, receipt.commission_id, "cancelled"), what="the child being closed")
    (sub,) = await host.ledger.select(parent_id=receipt.commission_id)
    assert (sub.status, sub.status_reason) == ("cancelled", "its parent finished")
    # (Asked again where the ledger could not be read at once: the child is not left as it was.)
    assert bool(failed) == (ledger != "readable")


async def _no_quota_left(commission_id: str) -> bool:
    return False


async def _a_team_at_work(host: Any, monkeypatch: Any, tmp_path: Path) -> SimpleNamespace:
    """A commission at work, with its session, and eighteen task agents it started, each stopped its own way.

    One cannot be stopped (its runtime does not answer, however often it is asked), one is
    stopped when it is asked again (the ledger was locked as it was stopped); one cannot have
    its stop written (the ledger is locked for it, however often it is asked), one has it
    written when it is asked again; one is stopped as ever. One is done and waits in its git
    worktree for the user to have it landed (stuck over that alone); one was read at work and
    waits so by the time its stop is written; one is being landed at the user's word; one
    waits so and cannot have its stop written either; one waited so and was taken up again
    (queued, its worktree on record as it was left). Three cannot have their stop written, and
    stand otherwise by then than as they were read: one waited so and is taken up again, one was
    at work and waits so, one waits so and cannot be read again either. A landing writes how two end this moment: one
    is being left for the user (its worktree on record as waiting, itself not stuck yet), the
    other's landing gives way to more that was said to it. One is gone from the ledger by the time
    its stop is written; one was read at work and is done by then, and one was read at work
    and is stopped (by the user) by then. What the commission started is read at the second
    asking; ``read_failures``: how many times that fails first.
    """
    from nekopower.host.ledger import Transition
    from nekopower.host.task_agents import _Session

    manager = host.task_agents
    # Asked again a moment later, not after a while.
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    members: dict[str, str] = {}
    for name in (
        "cannot be closed",
        "closed when asked again",
        "cannot be written",
        "written when asked again",
        "at work",
        "waits in its worktree",
        "waits by then",
        "being landed",
        "waits and cannot be written",
        "taken up again, cannot be written",
        "stuck by then, cannot be written",
        "waits, cannot be read or written",
        "taken up again",
        "on its way to wait",
        "landing gave way",
        "gone meanwhile",
        "done meanwhile",
        "stopped meanwhile",
    ):
        child = await _filed(host, name, parent_id=parent.id)
        await host.ledger.transition(child.id, "working", reason="test")
        members[name] = child.id

    async def tree(name: str, state: str) -> None:
        path = tmp_path / f"the-worktree-of-{name.replace(' ', '-')}"
        path.mkdir()
        await host.ledger.add_tree(
            id=f"the-tree-of-{name.replace(' ', '-')}", project_dir=str(tmp_path), path=str(path),
            workdir=str(path), state=state, commission_id=members[name],
        )

    async def waits(name: str, state: str) -> None:
        # Done, and stuck over its worktree alone (``tree_work``).
        await host.ledger.transition(members[name], "blocked", reason="test")
        await tree(name, state)

    # A landing writes how two of them end this moment (``_landing_ends``). One's changes are being
    # left for the user (``_left_for_the_user``): its worktree is on record as waiting, and it is not
    # on record as stuck yet. The other's landing gives way to more that was said to it: at work.
    await tree("on its way to wait", "unlanded")
    await tree("landing gave way", "active")
    landings = {members["on its way to wait"]: "blocked", members["landing gave way"]: None}
    for one in landings:
        manager._landing_ends[one] = asyncio.get_running_loop().create_future()
    written = manager._landing_end_written

    async def land(commission_id: str) -> None:
        # The landing goes on while it is waited for, and is through.
        if landings.get(commission_id) is not None:
            await host.ledger.transition(commission_id, landings[commission_id], reason="test")
        manager._landing_ends.pop(commission_id).set_result(None)

    async def end_written(commission_id: str) -> None:
        if commission_id in manager._landing_ends:
            asyncio.ensure_future(land(commission_id))
        await written(commission_id)

    monkeypatch.setattr(manager, "_landing_end_written", end_written)
    await waits("waits in its worktree", "held")
    await waits("waits and cannot be written", "held")
    await waits("taken up again, cannot be written", "held")
    await waits("waits, cannot be read or written", "held")
    # More was said to it: queued for a place (``_requeue``), its worktree on record as it was left
    # until it is at work in it (``_tree_at_work``).
    await waits("taken up again", "held")
    await host.ledger.transition(members["taken up again"], "queued", reason="test")
    # The user had it landed this moment: on record as being landed, and in hand (``_tree_in_hand``).
    await waits("being landed", "landing")
    manager._decided_for["the-tree-of-being-landed"] = members["being landed"]
    # In the order they were started: the one that cannot be closed comes first, and the others
    # after it are stopped all the same (or not, if a failure gave the rest up).
    seen = await host.ledger.select(parent_id=parent.id, oldest_first=True)
    assert [child.id for child in seen] == list(members.values())
    await waits("waits by then", "unlanded")
    # Read stuck, taken up again since; read at work, stuck over its worktree since.
    await host.ledger.transition(members["taken up again, cannot be written"], "queued", reason="test")
    await waits("stuck by then, cannot be written", "unlanded")
    await host.ledger.transition(members["done meanwhile"], "done", reason="test")
    await host.ledger.transition(members["stopped meanwhile"], "cancelled", reason="test")
    team = SimpleNamespace(
        parent=parent, members=members, seen=[child.id for child in seen], tried=[], closed=[], read_failures=1,
        unreadable={members["waits, cannot be read or written"]},
    )
    select, transition, abort, get = manager._ledger.select, manager._ledger.transition, manager.abort, manager._ledger.get
    unwritten = {members["written when asked again"]}
    unstopped = {members["closed when asked again"]}
    never_written = {
        members[name] for name in (
            "cannot be written", "waits and cannot be written", "taken up again, cannot be written",
            "stuck by then, cannot be written", "waits, cannot be read or written",
        )
    }

    async def look(commission_id: str) -> Any:
        if commission_id in team.unreadable:
            raise RuntimeError("the ledger cannot be read")
        return await get(commission_id)

    async def read(**criteria: Any) -> Any:
        if criteria.get("parent_id") == parent.id:
            if team.read_failures:
                team.read_failures -= 1
                raise RuntimeError("the ledger cannot be read")
            return seen
        return await select(**criteria)

    async def locked(commission_id: str, status: str, **kwargs: Any) -> Any:
        if commission_id in never_written or commission_id in unwritten:
            unwritten.discard(commission_id)
            raise RuntimeError("the ledger is locked")
        if commission_id == members["gone meanwhile"]:
            return Transition(applied=False, commission=None, previous=None, refusal="no such commission")
        return await transition(commission_id, status, **kwargs)

    async def recorded(commission_id: str) -> None:
        team.tried.append(commission_id)
        if commission_id == members["cannot be closed"]:
            raise RuntimeError("the runtime did not answer")
        if commission_id in unstopped:
            unstopped.discard(commission_id)
            raise RuntimeError("the ledger is locked")
        await abort(commission_id)

    async def close_session(session: Any) -> None:
        team.closed.append(session.commission_id)

    async def not_noted(*args: Any) -> None:
        # (What the request used is not what this is about.)
        return None

    monkeypatch.setattr(manager._ledger, "select", read)
    monkeypatch.setattr(manager._ledger, "transition", locked)
    monkeypatch.setattr(manager._ledger, "get", look)
    monkeypatch.setattr(manager, "abort", recorded)
    monkeypatch.setattr(manager, "_close_session", close_session)
    monkeypatch.setattr(manager, "_note_usage", not_noted)
    team.session = _Session(parent.id, session_id="the-parents-session", free=True)
    manager._sessions[parent.id] = team.session
    # Each at work in a session of its own: what is closed of them is seen.
    for name, one in members.items():
        manager._sessions[one] = _Session(one, session_id=f"the-session-of-{name.replace(' ', '-')}")
    return team


async def _ended_for_what_it_used(manager: Any, team: SimpleNamespace, end: str) -> Any:
    """End the commission as ``end`` says: its quota runs out partway through, or the usage the user allowed is used up."""
    try:
        if end == "quota":
            # A request of its own that found no quota left.
            return await manager._on_usage(team.session, {"type": "usage", "input": 100, "output": 10})
        # The last of the requests it had for handing over what it has.
        team.session.wind_up_left = 0
        return await manager._wind_up_step(team.session)
    finally:
        team.unreadable.clear()
        for one in (team.parent.id, *team.members.values()):
            manager._sessions.pop(one, None)
            manager._landing_ends.pop(one, None)
        manager._decided_for.pop("the-tree-of-being-landed", None)


@pytest.mark.parametrize("end", ["quota", "usage"])
async def test_each_task_agent_is_stopped_by_itself_when_the_commission_that_started_them_ends_for_what_it_used(
    hosts, tmp_path, monkeypatch, end
):
    from nekopower.host.task_agents import _QUOTA_RUN_REASON, _USAGE_REASON

    host = _host(hosts, tmp_path, ScriptedLLM([]), task_agent_meter=_no_quota_left)
    team = await _a_team_at_work(host, monkeypatch, tmp_path)

    said = await _ended_for_what_it_used(host.task_agents, team, end)

    ended = await host.ledger.get(team.parent.id)
    if end == "quota":
        assert said is None
        assert (ended.status, ended.status_reason) == ("failed", _QUOTA_RUN_REASON)
    else:
        # The run is told to stop all the same: a failure here would let it make the request.
        assert said == {"stop": True}
        assert (ended.status, ended.status_reason) == ("blocked", _USAGE_REASON)
    # What it started is read though the first reading failed. One that cannot be stopped is asked
    # as often as the ledger is (three times), and does not keep the next from being stopped; one
    # stopped when asked again is stopped so. One whose stop cannot be written is closed all the
    # same (on record it is at work), and one whose stop is written when asked again is stopped;
    # one that waits in its worktree for the user is left to wait, as when a commission ends
    # otherwise, and so is one that came to wait after it was read, one being landed at the
    # user's word, and one that waits and whose stop cannot be written; one taken up again since
    # its worktree came to wait is stopped as any other. A landing that writes how one ends is
    # waited for: one it leaves to wait for the user waits, one it gives way with is stopped. One
    # gone from the ledger meanwhile is closed all the same; one that ended meanwhile is not
    # closed, one that was stopped meanwhile is closed all the same. Those whose stop cannot be
    # written are looked at as they stand by then: one taken up again since it was read is
    # stopped, one stuck over its worktree since is not, and one that cannot be read again either
    # is taken as it was read (stuck).
    members = team.members
    assert team.read_failures == 0
    waiting = (
        "waits in its worktree", "waits by then", "being landed", "waits and cannot be written", "on its way to wait",
        "stuck by then, cannot be written", "waits, cannot be read or written",
    )
    left = (*waiting, "done meanwhile")
    asked = {"cannot be closed": 3, "closed when asked again": 2}
    assert team.tried == [members[name] for name in members if name not in left for _ in range(asked.get(name, 1))]
    after = {name: await host.ledger.get(one) for name, one in members.items()}
    assert {name: one.status for name, one in after.items()} == {
        "cannot be closed": "cancelled",
        "closed when asked again": "cancelled",
        "cannot be written": "working",
        "written when asked again": "cancelled",
        "at work": "cancelled",
        **dict.fromkeys(waiting, "blocked"),
        "taken up again, cannot be written": "queued",
        "taken up again": "cancelled",
        "landing gave way": "cancelled",
        "gone meanwhile": "working",
        "done meanwhile": "done",
        "stopped meanwhile": "cancelled",
    }
    stopped_with_it = (
        "cannot be closed", "closed when asked again", "written when asked again", "at work", "taken up again",
        "landing gave way",
    )
    for name in stopped_with_it:
        assert after[name].status_reason == "its parent finished"
    for name in (*waiting, "stopped meanwhile"):
        assert after[name].status_reason == "test"
    trees = {name: (await host.ledger.get_tree(f"the-tree-of-{name.replace(' ', '-')}")).state for name in waiting}
    assert trees == {
        "waits in its worktree": "held", "waits by then": "unlanded", "being landed": "landing",
        "waits and cannot be written": "held", "on its way to wait": "unlanded",
        "stuck by then, cannot be written": "unlanded", "waits, cannot be read or written": "held",
    }
    # Nothing goes on their record for it: a stop refused over the worktree is not noted.
    for name in waiting:
        assert await _events(host, members[name], "transition_refused") == []
    assert host.task_agents._landing_ends == {}
    # Their sessions are asked to close (the one whose stop cannot be written among them; not the
    # one that cannot be stopped, those that wait in their worktree, nor the one that ended
    # meanwhile), and the commission's own after.
    closed = (
        "closed when asked again",
        "cannot be written",
        "written when asked again",
        "at work",
        "taken up again, cannot be written",
        "taken up again",
        "landing gave way",
        "gone meanwhile",
        "stopped meanwhile",
    )
    assert team.closed == [*(members[name] for name in closed), team.parent.id]


@pytest.mark.parametrize("end", ["quota", "usage"])
async def test_a_commission_that_ends_for_what_it_used_is_closed_though_what_it_started_cannot_be_read(
    hosts, tmp_path, monkeypatch, end
):
    host = _host(hosts, tmp_path, ScriptedLLM([]), task_agent_meter=_no_quota_left)
    team = await _a_team_at_work(host, monkeypatch, tmp_path)
    # Not even when asked again.
    team.read_failures = 99

    said = await _ended_for_what_it_used(host.task_agents, team, end)

    assert said == (None if end == "quota" else {"stop": True})
    # Asked as often as a reading at the end of a run is (``_looked``), and then given up on.
    assert team.read_failures == 99 - 3
    assert (await host.ledger.get(team.parent.id)).status == ("failed" if end == "quota" else "blocked")
    assert team.tried == []
    assert team.closed == [team.parent.id]


async def test_a_commission_that_is_over_leaves_the_task_agents_that_wait_in_their_worktree_to_wait(
    hosts, tmp_path, monkeypatch
):
    """As any commission ends (``_end_what_it_started``): whether what it started waits in its worktree is looked at as each one's end is written."""
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    manager = host.task_agents
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    parent = await _filed(host, "do the work")
    await host.ledger.transition(parent.id, "working", reason="test")
    members: dict[str, str] = {}
    for name in (
        "at work",
        "cannot be written",
        "waits in its worktree",
        "waits and cannot be written",
        "taken up again",
        "taken up again meanwhile",
        "landed meanwhile",
        "landed while being landed",
        "waits by then",
        "being landed",
    ):
        child = await _filed(host, name, parent_id=parent.id)
        await host.ledger.transition(child.id, "working", reason="test")
        members[name] = child.id
    await host.ledger.transition(parent.id, "done", reason="test")

    def tree_of(name: str) -> str:
        return f"the-tree-of-{name.replace(' ', '-')}"

    async def waits(name: str, state: str) -> None:
        # Done, and stuck over its worktree alone (``tree_work``).
        await host.ledger.transition(members[name], "blocked", reason="test")
        path = tmp_path / tree_of(name)
        path.mkdir()
        await host.ledger.add_tree(
            id=tree_of(name), project_dir=str(tmp_path), path=str(path), workdir=str(path), state=state,
            commission_id=members[name],
        )

    for name in (
        "waits in its worktree", "waits and cannot be written", "landed meanwhile", "taken up again",
        "taken up again meanwhile",
    ):
        await waits(name, "held")
    # More was said to it: queued for a place (``_requeue``), its worktree on record as it was left
    # until it is at work in it (``_tree_at_work``).
    await host.ledger.transition(members["taken up again"], "queued", reason="test")
    # The user had it landed as the end begins: in hand (``_tree_in_hand``), on record as being
    # landed, and at work again on its way to being done (``_landed_at_the_users_word``).
    await waits("landed while being landed", "landing")
    await host.ledger.transition(members["landed while being landed"], "working", reason="landing")
    manager._decided_for[tree_of("landed while being landed")] = members["landed while being landed"]
    select, transition, abort = manager._ledger.select, manager._ledger.transition, manager.abort
    after_reading: list[str] = []

    async def read(**criteria: Any) -> Any:
        found = await select(**criteria)
        if criteria.get("parent_id") == parent.id and not after_reading:
            after_reading.append("done")
            # After what it started is read, before their ends are written: one comes to wait
            # for the user, one is being landed at the user's word (on record as being landed,
            # and in hand), one is landed and done, the one that was being landed is done, and
            # more is said to one that waited (it was read stuck).
            await waits("waits by then", "unlanded")
            await waits("being landed", "landing")
            manager._decided_for[tree_of("being landed")] = members["being landed"]
            await transition(members["landed meanwhile"], "working", reason="landed")
            await transition(members["landed meanwhile"], "done", reason="landed")
            await host.ledger.update_tree(tree_of("landed meanwhile"), state="discarding")
            await transition(members["landed while being landed"], "done", reason="landed")
            await host.ledger.update_tree(tree_of("landed while being landed"), state="discarding")
            manager._decided_for.pop(tree_of("landed while being landed"), None)
            await transition(members["taken up again meanwhile"], "queued", reason="test")
        return found

    async def locked(commission_id: str, status: str, **kwargs: Any) -> Any:
        if commission_id in (members["cannot be written"], members["waits and cannot be written"]):
            raise RuntimeError("the ledger is locked")
        return await transition(commission_id, status, **kwargs)

    tried: list[str] = []

    async def recorded(commission_id: str) -> None:
        tried.append(commission_id)
        await abort(commission_id)

    async def unreadable(**criteria: Any) -> Any:
        # Which worktrees wait for the user cannot be read apart: that is looked at only as each
        # one's end is written, in the same transaction.
        raise RuntimeError("the worktrees cannot be read")

    monkeypatch.setattr(manager._ledger, "trees", unreadable)
    monkeypatch.setattr(manager._ledger, "select", read)
    monkeypatch.setattr(manager._ledger, "transition", locked)
    monkeypatch.setattr(manager, "abort", recorded)
    try:
        await manager._end_what_it_started(parent.id)
    finally:
        manager._decided_for.pop(tree_of("being landed"), None)
        manager._decided_for.pop(tree_of("landed while being landed"), None)

    # Those that wait for the user are left to wait, looked at as their end is written (also one
    # that came to wait after what the commission started was read, and one being landed at the
    # user's word); one that is stuck and whose end cannot be written is left as it is. Those that
    # ended meanwhile are not stopped: their own end lets them go. The one at work is ended and
    # stopped, and so are those taken up again since their worktree came to wait, before what the
    # commission started was read or after; one whose end cannot be written is stopped all the same.
    stopped = ["at work", "cannot be written", "taken up again", "taken up again meanwhile"]
    assert sorted(tried) == sorted(members[name] for name in stopped)
    after = {name: await host.ledger.get(one) for name, one in members.items()}
    waiting = ("waits in its worktree", "waits and cannot be written", "waits by then", "being landed")
    assert {name: one.status for name, one in after.items()} == {
        "at work": "cancelled",
        "cannot be written": "working",
        **dict.fromkeys(waiting, "blocked"),
        "taken up again": "cancelled",
        "taken up again meanwhile": "cancelled",
        "landed meanwhile": "done",
        "landed while being landed": "done",
    }
    for name in ("at work", "taken up again", "taken up again meanwhile"):
        assert after[name].status_reason == "its parent finished"
    for name in waiting:
        assert after[name].status_reason == "test"
    # Nothing goes on their record for it: a stop refused over the worktree, or because it ended
    # meanwhile, is not noted.
    for name in (*waiting, "landed meanwhile", "landed while being landed"):
        assert await _events(host, members[name], "transition_refused") == []
    trees = {name: (await host.ledger.get_tree(tree_of(name))).state for name in (*waiting, "landed meanwhile")}
    assert trees == {
        "waits in its worktree": "held", "waits and cannot be written": "held", "waits by then": "unlanded",
        "being landed": "landing", "landed meanwhile": "discarding",
    }


async def test_a_parent_woken_by_a_result_is_not_ended_by_its_earlier_run(hosts, tmp_path):
    release, wait = _gate()
    parent = ScriptedLLM(
        [
            [call("subagent", {"description": "count the files", "prompt": "Count the files."}), finish("tool_calls")],
            [wait, say("Counting has started."), finish()],
            _report("ready", "there are 3 files"),
        ]
    )
    child = ScriptedLLM([[say("3 files"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: parent if spec.top_level else child)
    handle = host.task_agents._handle

    async def parent_ends_meanwhile(event: dict[str, Any]) -> None:
        if event.get("type") == "ended" and event.get("reason") == "completed":
            commission = await host.ledger.get(str(event.get("session_id")))
            if commission is not None and commission.parent_id is not None:
                # The child's result is handled only once the parent's run
                # has ended too, so that run's "ended" waits behind it.
                lead = host.task_agents._builtin_runtime.core._sessions[commission.parent_id]
                release.set()
                await wait_until(lambda: not lead.running, what="the parent's run ending")
        await handle(event)

    host.task_agents._handle = parent_ends_meanwhile

    receipt = await _dispatch(host, "tell me how many files are in the folder")

    done = await wait_status(host, receipt.commission_id, "done")
    # The result is that of the run the child's result started.
    assert done.result_summary == "there are 3 files"
    assert len(parent.requests) == 3
    assert any("[child task agent agent-1 finished: completed]" in str(message.get("content")) for message in parent.requests[2])


async def _blocked_with_closing_session(host: Any, text: str) -> Any:
    """A blocked commission whose old session is still on its way out."""
    from nekopower.host.task_agents import _Session

    commission = await _filed(host, text)
    await host.ledger.transition(commission.id, "working", reason="test")
    await host.ledger.transition(commission.id, "blocked", reason="test")
    session = _Session(commission.id)
    session.closing = True
    host.task_agents._sessions[commission.id] = session
    return commission


async def test_a_retry_whose_old_session_closes_meanwhile_still_starts(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    commission = await _blocked_with_closing_session(host, "sort the photos")
    real_transition = host.ledger.transition

    async def closing_meanwhile(commission_id: str, status: str, **kwargs: Any) -> Any:
        if status == "queued":
            # The old session's "closed" arrives while the status is written:
            # the place comes free while the queue is still empty.
            await host.task_agents._release(commission_id)
        return await real_transition(commission_id, status, **kwargs)

    monkeypatch.setattr(host.ledger, "transition", closing_meanwhile)
    host.task_agents._candidates[commission.id] = ("weather",)
    start = host.task_agents._start
    candidates_at_start: list[Any] = []

    async def recording_start(commission_id: str, **kwargs: Any) -> bool:
        candidates_at_start.append(host.task_agents._candidates.get(commission_id))
        return await start(commission_id, **kwargs)

    monkeypatch.setattr(host.task_agents, "_start", recording_start)

    assert await host.task_agents.tell(commission.id, "the drive is E: now") is True

    await wait_status(host, commission.id, "done", timeout=5)
    assert host.task_agents.queued == []
    # Its candidate plugins went along with the retry.
    assert candidates_at_start == [("weather",)]


async def test_a_retry_queued_while_shutting_down_is_failed_not_left_queued(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    commission = await _blocked_with_closing_session(host, "sort the photos")
    real_transition = host.ledger.transition
    shutting: list[Any] = []

    async def shut_down_meanwhile(commission_id: str, status: str, **kwargs: Any) -> Any:
        if status == "queued" and not shutting:
            # Shutting down starts while the status is written and empties
            # the queue before the retry is in it.
            shutting.append(asyncio.ensure_future(host.task_agents.shutdown()))
            await wait_until(lambda: host.task_agents._closed, what="shutting down starting")
        return await real_transition(commission_id, status, **kwargs)

    monkeypatch.setattr(host.ledger, "transition", shut_down_meanwhile)

    # On record by then, and said once the commission is taken up again.
    assert await host.task_agents.tell(commission.id, "the drive is E: now") is True
    assert untold(host, commission.id) == ["the drive is E: now"]

    await asyncio.wait_for(shutting[0], 5)
    after = await host.ledger.get(commission.id)
    assert (after.status, after.status_reason) == ("failed", "the host was shut down")
    assert host.task_agents.queued == []


async def test_what_is_said_to_a_queued_retry_survives_its_old_session_closing(hosts, tmp_path):
    llm = ScriptedLLM([[say("photos sorted"), finish()]])
    host = _host(hosts, tmp_path, lambda spec: llm)
    commission = await _blocked_with_closing_session(host, "sort the photos")

    assert await host.task_agents.tell(commission.id, "the drive is E: now") is True
    assert (await host.ledger.get(commission.id)).status == "queued"
    assert await host.task_agents.tell(commission.id, "and skip the screenshots") is True
    # Now the old session is gone and the retry takes its place.
    await host.task_agents._release(commission.id)

    await wait_status(host, commission.id, "done", timeout=5)
    sent = "\n".join(str(message.get("content")) for message in llm.requests[0])
    assert "the drive is E: now" in sent
    assert "and skip the screenshots" in sent


async def test_a_retry_waiting_for_a_place_can_be_stopped(hosts, tmp_path):
    release, wait = _gate()
    scripts = {
        "sort the photos": ScriptedLLM([[wait, say("photos sorted"), finish()]]),
        "back up the notes": ScriptedLLM([[say("notes backed up"), finish()]]),
    }

    pick = scripts_by_commission(scripts)

    host = _host(hosts, tmp_path, pick, max_task_agents=1)
    first = await _dispatch(host, "sort the photos")
    await wait_status(host, first.commission_id, "working")
    second = await _filed(host, "back up the notes")
    await host.ledger.transition(second.id, "working", reason="test")
    await host.ledger.transition(second.id, "failed", reason="test")

    # No place is free: the retry waits, and says so.
    assert await host.task_agents.tell(second.id, "try drive E: this time") is True
    assert (await host.ledger.get(second.id)).status == "queued"
    assert host.task_agents.queued == [second.id]

    stopped = await host.abort(second.id)
    assert stopped is not None and stopped.status == "cancelled"
    release.set()
    await wait_status(host, first.commission_id, "done")
    await host.brain.settle()
    assert (await host.ledger.get(second.id)).status == "cancelled"
    assert scripts["back up the notes"].requests == []


async def _ended(host: Any, commission_id: str) -> bool:
    return any(event.payload.get("reason") == "completed" for event in await _events(host, commission_id, "ended"))


async def _child_working(host: Any, commission_id: str) -> bool:
    """Whether the first child task agent is working and its start is over.

    The ledger says ``working`` before the start is done with the session: a
    stop that comes in between is seen by the start, which closes the session
    itself, rather than by the stop. Tests that look at what the stop does wait
    for the session to be ready as well.
    """
    children = await host.ledger.select(parent_id=commission_id)
    if not children or children[0].status != "working":
        return False
    session = host.task_agents._sessions.get(children[0].id)
    return session is not None and session.ready


async def test_a_task_agent_being_started_outlives_whoever_handed_it_over(tmp_path, hosts):
    llm = ScriptedLLM([_report("ready", "sorted")])
    inner = scripted_runtime(lambda spec: llm)
    may_start = asyncio.Event()
    starting = asyncio.Event()

    class SlowStart:
        """A runtime whose sessions take a while to come up."""

        def __init__(self, on_event: Any, callbacks: Any) -> None:
            self._runtime = inner(on_event, callbacks)

        async def start(self, spec: Any) -> None:
            starting.set()
            await may_start.wait()
            await self._runtime.start(spec)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._runtime, name)

    host = make_host(tmp_path, None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM(), runtime_factory=SlowStart)
    hosts.append(host)
    receipt = await _dispatch(host, "sort the photos")
    await asyncio.wait_for(starting.wait(), 5)

    # The second round, which handed the commission over, is cancelled while
    # the session is still coming up.
    host.brain._work[receipt.commission_id].cancel()
    await asyncio.sleep(0.05)
    assert host.task_agents.running == [receipt.commission_id]
    may_start.set()

    # The session is neither lost nor left half set up: the work gets done.
    done = await wait_status(host, receipt.commission_id, "done")
    assert done.result_summary == "sorted"


async def test_a_start_shutdown_gives_up_on_leaves_no_commission_working(tmp_path, hosts, monkeypatch):
    from nekopower.host import task_agents as task_agents_module

    inner = scripted_runtime(lambda spec: ScriptedLLM([_report("ready", "sorted")]))
    starting = asyncio.Event()

    class NeverStarts:
        """A runtime whose session never comes up."""

        def __init__(self, on_event: Any, callbacks: Any) -> None:
            self._runtime = inner(on_event, callbacks)

        async def start(self, spec: Any) -> None:
            starting.set()
            await asyncio.Event().wait()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._runtime, name)

    monkeypatch.setattr(task_agents_module, "_SHUTDOWN_START_WAIT_SECONDS", 0.2)
    host = make_host(tmp_path, None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM(), runtime_factory=NeverStarts)
    hosts.append(host)
    receipt = await _dispatch(host, "sort the photos")
    await asyncio.wait_for(starting.wait(), 5)
    # Recorded as working before the runtime was asked to start the session.
    assert (await host.ledger.get(receipt.commission_id)).status == "working"

    await host.task_agents.shutdown()

    failed = await host.ledger.get(receipt.commission_id)
    assert (failed.status, failed.status_reason) == ("failed", "the host was shut down")


async def test_starting_a_queued_commission_does_not_hold_up_runtime_events(tmp_path, hosts):
    inner = scripted_runtime(lambda spec: ScriptedLLM([_report("ready", "done")]))
    may_start = asyncio.Event()
    second_starting = asyncio.Event()
    starts: list[str] = []

    class SlowSecondStart:
        """A runtime whose second session takes a while to come up."""

        def __init__(self, on_event: Any, callbacks: Any) -> None:
            self._runtime = inner(on_event, callbacks)

        async def start(self, spec: Any) -> None:
            starts.append(spec.session_id)
            if len(starts) == 2:
                second_starting.set()
                await may_start.wait()
            await self._runtime.start(spec)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._runtime, name)

    host = make_host(
        tmp_path,
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=SlowSecondStart,
        max_task_agents=1,
    )
    hosts.append(host)
    first = await _filed(host, "sort the photos")
    second = await _filed(host, "back up the notes")
    await host.task_agents.submit(first)
    await host.task_agents.submit(second)
    assert host.task_agents.queued == [second.id]

    # The first one ends; its place goes to the second, whose session is slow to come up.
    await asyncio.wait_for(second_starting.wait(), 5)

    # Meanwhile the events that arrived are still handled.
    await asyncio.wait_for(host.task_agents.settle(), 2)
    assert (await host.ledger.get(first.id)).status == "done"
    # The start is one that shutting down waits for.
    assert host.task_agents._starting

    may_start.set()
    done = await wait_status(host, second.id, "done")
    assert done.result_summary == "done"


# ---------------------------------------------------------------------------
# Pictures, the desktop and the browser
# ---------------------------------------------------------------------------


class RecordingRuntime:
    """A runtime that opens no session: it records what it is told and says what a test has it say."""

    def __init__(self, on_event: Any, callbacks: Any) -> None:
        del callbacks
        self._on_event = on_event
        self.specs: list[Any] = []
        self.sent: list[tuple[str, str, str]] = []
        # Whether each prompt was said to open a commission.
        self.openings: list[bool] = []
        # The number each text was sent under, in the order of ``sent``.
        self.serials: list[int | None] = []
        self.closed: list[str] = []
        # Whether what it took is in its record: the session is there to go on in, and else begun anew.
        self.keeps_a_record = False

    async def start(self, spec: Any) -> None:
        self.specs.append(spec)

    async def prompt(self, session_id: str, text: str, *, opening: bool = False, serial: int | None = None) -> None:
        self.sent.append(("prompt", session_id, text))
        self.openings.append(opening)
        self.serials.append(serial)

    async def steer(
        self, session_id: str, text: str, *, human: bool = True, serial: int | None = None
    ) -> None:
        self.sent.append(("steer", session_id, text))
        self.serials.append(serial)

    async def close(self, session_id: str) -> None:
        self.closed.append(session_id)
        self.say(session_id, "ended", reason="closed")

    async def shutdown(self) -> None:
        return None

    def say(self, session_id: str, kind: str, **fields: Any) -> None:
        """Hand the host one session event, as a runtime does."""
        if kind == "taken" and self.keeps_a_record:
            from nekopower.host.paths import TRANSCRIPT_NAME

            (Path(self.specs[-1].session_dir) / TRANSCRIPT_NAME).write_text("{}\n", encoding="utf-8")
        self._on_event({"type": kind, "session_id": session_id, **fields})


def _recording_host(hosts: list[Any], tmp_path: Path, **kwargs: Any) -> tuple[Any, list[RecordingRuntime]]:
    runtimes: list[RecordingRuntime] = []

    def factory(on_event: Any, callbacks: Any) -> RecordingRuntime:
        runtimes.append(RecordingRuntime(on_event, callbacks))
        return runtimes[-1]

    kwargs.setdefault("task_agent_model", fake_model)
    host = make_host(tmp_path, None, decision_llm=FakeDecisionLLM(), runtime_factory=factory, **kwargs)
    hosts.append(host)
    return host, runtimes


async def _started(
    host: Any, runtimes: list[RecordingRuntime], text: str = "tidy the desktop"
) -> tuple[Any, RecordingRuntime]:
    """File a commission and return it once its session has been given its work."""
    commission = await _filed(host, text)
    assert await host.task_agents.submit(commission)
    runtime = runtimes[0]
    # What the commission is, is the message that opens it in its session.
    kind, session, said = runtime.sent[-1]
    assert (kind, session, runtime.openings[-1]) == ("prompt", commission.id, True) and text in said
    return commission, runtime


async def test_a_start_that_fails_after_a_runtime_opened_its_session_closes_it_before_the_session_is_let_go(
    hosts, tmp_path, monkeypatch
):
    host, runtimes = _recording_host(hosts, tmp_path)
    await host.space.touch_project("Budget app")
    told = RecordingRuntime.prompt
    order: list[str] = []

    async def cannot_be_told(
        self: Any, session_id: str, text: str, *, opening: bool = False, **_options: Any
    ) -> None:
        if not order:
            order.append("refused")
            raise RuntimeError("the runtime went away")
        order.append("told")
        await told(self, session_id, text, opening=opening)

    closing = RecordingRuntime.close

    async def close(self: Any, session_id: str) -> None:
        order.append("closed")
        await closing(self, session_id)

    monkeypatch.setattr(RecordingRuntime, "prompt", cannot_be_told)
    monkeypatch.setattr(RecordingRuntime, "close", close)
    first = await _filed(host, "add a CSV export to the budget app")
    await host.task_agents.submit(first)
    failed = await wait_status(host, first.id, "failed")
    assert "the runtime went away" in failed.status_reason
    await host.task_agents.settle()
    await wait_until(lambda: host.task_agents._held_by == {}, what="the session being let go")

    # The runtime had opened the session before the start failed: it was closed there, and
    # the next commission of the project is started in it only after that.
    (runtime,) = runtimes
    assert runtime.closed == [first.id]
    second = await _filed(host, "add a chart to the budget app")
    assert await host.task_agents.submit(second)
    assert [spec.session_id for spec in runtime.specs] == [first.id, first.id]
    assert order == ["refused", "closed", "told"]


@pytest.mark.parametrize(
    ("error", "taken", "told_again"),
    [
        # Said by the runtime of a run it carried out: what it was sent is in its transcript.
        ("the model returned no response", True, False),
        # Likewise, of a run that took nothing of what it was sent (the agent refused it, say).
        ("the service is busy", False, True),
        # Said by the host for a runtime process that went away: nothing tells how far it got.
        ("the runtime process exited", True, True),
    ],
)
async def test_what_a_commission_is_is_said_again_after_a_runtime_process_that_went_away(
    hosts, tmp_path, error, taken, told_again
):
    from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

    assert PROCESS_EXITED_ERROR == "the runtime process exited"
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    # As a session directory with something said in it has.
    session_dir = Path((await host.ledger.get(commission.id)).session_dir)
    (session_dir / "transcript.jsonl").write_text("{}\n", encoding="utf-8")

    if taken:
        runtime.say(commission.id, "taken", inputs=1)
    runtime.say(commission.id, "ended", reason="error", error=error, inputs=1)
    await wait_status(host, commission.id, "failed")
    await host.task_agents.settle()
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")

    assert await host.task_agents.tell(commission.id, "try once more")
    await wait_until(lambda: len(runtime.sent) >= 2, what="the commission being taken up again")
    kind, _session, said = runtime.sent[-1]
    assert (kind, runtime.openings[-1]) == ("prompt", told_again)
    assert said.startswith(f"Commission {commission.id}\n") is told_again
    assert said.endswith("try once more")


async def _fails_and_goes_on(host: Any, runtime: RecordingRuntime, commission_id: str, **ended: Any) -> str:
    """The run fails; returns what the commission is given as the user says ``go on``."""
    runtime.say(commission_id, "ended", reason="error", error="the model cannot be reached", **ended)
    await wait_status(host, commission_id, "failed")
    await host.task_agents.settle()
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")
    before = len(runtime.sent)
    assert await host.task_agents.tell(commission_id, "go on")
    await wait_until(lambda: len(runtime.sent) > before, what="the commission being taken up again")
    kind, _session, said = runtime.sent[-1]
    assert (kind, len(runtime.sent)) == ("prompt", before + 1)
    return said


async def test_what_a_run_refused_or_did_not_take_is_told_with_the_next_in_the_order_it_was_said(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    runtime.keeps_a_record = True
    for text in ("one", "two", "three"):
        assert await host.task_agents.tell(commission.id, text)
    # What nobody said stays so, for when it is told again.
    assert await host.task_agents.tell(commission.id, "four", human=False)
    assert [said for _kind, _session, said in runtime.sent[1:]] == ["one", "two", "three", "four"]
    runtime.say(commission.id, "taken", inputs=1)
    # The first is refused: what the runtime calls its second text from here on is "two".
    runtime.say(commission.id, "error", command="steer", message="busy", serial=runtime.serials[1])
    runtime.say(commission.id, "taken", inputs=2)
    await host.task_agents.settle()
    assert [(word.text, word.by_the_user, word.back) for word in host.task_agents._untold.of(commission.id)] == [
        ("one", True, True), ("three", True, False), ("four", False, False),
    ]

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=4)

    assert said == "one\n\nthree\n\nfour\n\ngo on"


@pytest.mark.parametrize("by", ["a child", "a note that waited", "a wake"])
async def test_what_comes_to_a_session_some_other_way_is_told_again_where_it_was_not_taken(hosts, tmp_path, by):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    if by == "a child":
        await agents._tell_parent(
            SimpleNamespace(parent_id=commission.id, name="agent-9", id="child", source="task_agent"),
            "completed", "drafts listed",
        )
    elif by == "a note that waited":
        await to_be_said(agents, commission.id, "drafts listed")
        assert await agents._say(commission.id)
    else:
        await to_be_said(agents, commission.id, "drafts listed", kind="host")
        assert await agents._say(commission.id, reason="a result")
    kind, _session, sent = runtime.sent[-1]
    assert kind == "steer" and "drafts listed" in sent
    runtime.say(commission.id, "taken", inputs=1)

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=2)

    assert said.endswith(f"{sent}\n\ngo on")


async def test_what_waited_for_the_user_to_answer_first_is_told_with_the_next(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    runtime.say(commission.id, "taken", inputs=1)
    await host.task_agents.settle()
    session = host.task_agents._sessions[commission.id]
    # It waits for its user: what nobody said is no answer to that, and waits as well.
    session.awaiting_prompt = True
    assert await host.task_agents.tell(commission.id, "drafts listed", human=False)
    assert untold(host, commission.id) == ["drafts listed"] and len(runtime.sent) == 1

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=1)

    assert said.endswith("drafts listed\n\ngo on")


@pytest.mark.parametrize("taken", [False, True])
async def test_an_answer_that_was_refused_and_sent_anew_is_not_told_twice(hosts, tmp_path, taken):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    runtime.say(commission.id, "taken", inputs=1)
    await to_be_said(host, commission.id, '[answer from "build"] It is under dist/.', kind="asked")
    assert await host.task_agents._say(commission.id, reason="an answer")
    assert "It is under dist/." in runtime.sent[-1][2]
    runtime.say(commission.id, "error", command="steer", message="busy", serial=runtime.serials[-1])
    await wait_until(lambda: len(runtime.sent) == 3, what="the answer being sent anew")
    assert "It is under dist/." in runtime.sent[-1][2]
    if taken:
        runtime.say(commission.id, "taken", inputs=2)

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=2)

    assert said.count("It is under dist/.") == (0 if taken else 1), said


async def test_an_answer_refused_as_its_run_fails_is_told_once(hosts, tmp_path, monkeypatch):
    host, runtimes = _recording_host(hosts, tmp_path)
    agents = host.task_agents
    commission, runtime = await _started(host, runtimes)
    runtime.say(commission.id, "taken", inputs=1)
    answer = '[answer from "build"] It is under dist/.'
    await to_be_said(agents, commission.id, answer, kind="asked")
    assert await agents._say(commission.id, reason="an answer")
    fail = agents._fail

    async def slow(commission_id: str, reason: str, **how: Any) -> Any:
        # Its commission is still at work on record, and it would be sent anew: not into a session that failed.
        assert untold(agents, commission_id) == [answer]
        assert await agents._say(commission_id) and len(runtime.sent) == 2
        return await fail(commission_id, reason, **how)

    monkeypatch.setattr(agents, "_fail", slow)
    runtime.say(commission.id, "error", command="steer", message="busy", serial=runtime.serials[-1])

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=1)

    assert said.count("It is under dist/.") == 1, said


async def test_the_same_word_said_twice_is_told_twice(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    runtime.say(commission.id, "taken", inputs=1)
    # One character is one object to Python, however often it is said.
    assert await host.task_agents.tell(commission.id, "1")
    runtime.say(commission.id, "error", command="steer", message="busy", serial=runtime.serials[-1])
    await host.task_agents.settle()
    assert await host.task_agents.tell(commission.id, "1")

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=2)

    assert said.endswith("\n\n1\n\n1\n\ngo on")


async def test_what_a_run_was_at_work_on_as_it_failed_is_not_told_again(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    for text in ("one", "two"):
        assert await host.task_agents.tell(commission.id, text)
    runtime.say(commission.id, "taken", inputs=1)

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=2, worked_on=[2])

    assert said.endswith("two\n\ngo on") and "one" not in said.split("\n\n")


async def test_what_is_said_as_the_failure_is_being_written_is_told_with_the_next(hosts, tmp_path, monkeypatch):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    fail = host.task_agents._fail

    async def said_meanwhile(commission_id: str, reason: str, **how: Any) -> Any:
        assert await host.task_agents.tell(commission_id, "one")
        return await fail(commission_id, reason, **how)

    monkeypatch.setattr(host.task_agents, "_fail", said_meanwhile)
    runtime.say(commission.id, "taken", inputs=1)

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=1)

    assert said.endswith("one\n\ngo on")


async def test_what_was_said_to_a_commission_that_was_stopped_is_not_kept(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    assert await host.task_agents.tell(commission.id, "one")
    session = host.task_agents._sessions[commission.id]

    await host.abort(commission.id)
    # Its run answers the stop with an error, before the session is closed.
    assert session.closing
    await host.task_agents._act_on_end(session, {"type": "ended", "reason": "error", "error": "stopped", "inputs": 2})

    assert untold(host, commission.id) == [] and await host.ledger.to_tell_waiting(commission.id) == []


@pytest.mark.parametrize("came_to", ["taken", "refused", "unknown"])
async def test_what_was_said_before_a_redirect_is_not_told_again_once_that_was_taken(
    hosts, tmp_path, monkeypatch, came_to
):
    refused: list[int] = []

    async def redirect(self: Any, session_id: str, text: str, *, serial: int | None = None, **_options: Any) -> None:
        self.sent.append(("redirect", session_id, text))
        self.serials.append(serial)
        if refused:
            raise RuntimeError("the runtime went away")

    monkeypatch.setattr(RecordingRuntime, "redirect", redirect, raising=False)
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    runtime.keeps_a_record = True
    assert await host.task_agents.tell(commission.id, "one")
    assert await host.task_agents.tell(commission.id, "from the test runner", human=False)
    assert await host.task_agents.redirect(commission.id, "the other way")
    assert await host.task_agents.tell(commission.id, "two")
    # One that could not be sent was turned down there and then, and changes nothing.
    refused.append(1)
    assert not await host.task_agents.redirect(commission.id, "a third way")
    runtime.say(commission.id, "taken", inputs=1)
    if came_to == "taken":
        runtime.say(commission.id, "taken", inputs=4)
    elif came_to == "refused":
        # Told so by an event: the call itself went through.
        runtime.say(commission.id, "error", command="redirect", message="busy", serial=runtime.serials[3])

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=5)

    # Not known to be taken, it stopped nothing for sure: what was said before it is told as well.
    told = ["from the test runner", "two"] if came_to == "taken" else ["one", "from the test runner", "the other way", "two"]
    assert said == "\n\n".join([*told, "go on"])


async def test_what_is_said_one_after_the_other_as_what_it_started_is_ended_keeps_its_order(hosts, tmp_path, monkeypatch):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    end_others, failed, said = agents._end_what_it_started, asyncio.Event(), asyncio.Event()

    async def slow(commission_id: str) -> None:
        failed.set()
        await said.wait()
        await end_others(commission_id)

    monkeypatch.setattr(agents, "_end_what_it_started", slow)
    runtime.say(commission.id, "taken", inputs=1)
    assert await agents.tell(commission.id, "keep the logo")
    before = len(runtime.sent)
    runtime.say(commission.id, "ended", reason="error", error="the model cannot be reached", inputs=2)
    await asyncio.wait_for(failed.wait(), 10)
    # Taken up again by the first, and joined by the second, before its old session is on its way out.
    for text in ("use blue", "no, use red"):
        assert await agents.tell(commission.id, text)
    said.set()
    await wait_until(lambda: len(runtime.sent) > before, what="the commission being taken up again")
    await agents.settle()

    assert "\n\n".join(text for _kind, _session, text in runtime.sent[before:]).endswith(
        "keep the logo\n\nuse blue\n\nno, use red"
    )


async def test_what_is_said_one_after_the_other_as_a_failed_session_closes_keeps_its_order(hosts, tmp_path, monkeypatch):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    closing, may_close = asyncio.Event(), asyncio.Event()
    close = RecordingRuntime.close

    async def slow(self: Any, session_id: str) -> None:
        closing.set()
        await may_close.wait()
        await close(self, session_id)

    monkeypatch.setattr(RecordingRuntime, "close", slow)
    runtime.say(commission.id, "taken", inputs=1)
    assert await host.task_agents.tell(commission.id, "keep the logo")
    before = len(runtime.sent)
    runtime.say(commission.id, "ended", reason="error", error="the model cannot be reached", inputs=2)
    await wait_status(host, commission.id, "failed")
    await asyncio.wait_for(closing.wait(), 10)
    for text in ("go on", "use blue", "no, use red"):
        assert await host.task_agents.tell(commission.id, text)
    may_close.set()
    await wait_until(lambda: len(runtime.sent) > before, what="the commission being taken up again")
    await host.task_agents.settle()

    assert "\n\n".join(said for _kind, _session, said in runtime.sent[before:]).endswith(
        "keep the logo\n\ngo on\n\nuse blue\n\nno, use red"
    )


@pytest.mark.parametrize("worked_on", [[], [2]])
async def test_a_session_whose_agent_was_handed_what_came_from_outside_is_known_to_hold_it(hosts, tmp_path, worked_on):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    runtime.say(commission.id, "taken", inputs=1)
    # What a task agent it started read on the web comes to it, and its turn fails: no word of whether it took it.
    await agents._tell_parent(
        SimpleNamespace(parent_id=commission.id, name="agent-9", id="child", source="task_agent"),
        "completed", "as the page says", child_tainted=True,
    )
    session_id = agents._sessions[commission.id].session_id
    assert session_id not in agents._tainted_sessions
    runtime.say(
        commission.id, "ended", reason="error", error="the service is busy", inputs=2, open_inputs=[2], worked_on=worked_on,
    )
    await wait_status(host, commission.id, "failed")
    await agents.settle()

    assert session_id in agents._tainted_sessions


async def test_it_is_known_to_hold_it_also_where_the_host_shuts_down_before_it_looked_at_the_end(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    runtime.say(commission.id, "taken", inputs=1)
    await agents.settle()
    await agents._tell_parent(
        SimpleNamespace(parent_id=commission.id, name="agent-9", id="child", source="task_agent"),
        "completed", "as the page says", child_tainted=True,
    )
    session_id = agents._sessions[commission.id].session_id
    # The end of its run is in, and whoever acts on it is stopped by now (nothing is awaited here).
    runtime.say(commission.id, "ended", reason="error", error="the service is busy", inputs=2, open_inputs=[2])
    assert session_id not in agents._tainted_sessions
    agents._owe_what_is_left()

    assert session_id in agents._tainted_sessions


async def test_what_a_start_said_is_not_kept_once_it_was_taken_though_the_start_fails(hosts, tmp_path, monkeypatch):
    prompt, steer = RecordingRuntime.prompt, RecordingRuntime.steer
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    runtime.say(commission.id, "taken", inputs=1)

    async def taken_at_once(self: Any, session_id: str, text: str, **options: Any) -> None:
        await prompt(self, session_id, text, **options)
        self.say(session_id, "taken", inputs=1)
        await wait_until(lambda: agents._sessions[session_id].taken == 1, what="it being heard of")
        assert await agents.tell(session_id, "use blue")

    async def goes_away(self: Any, session_id: str, text: str, **options: Any) -> None:
        raise RuntimeError("the runtime went away")

    runtime.say(commission.id, "ended", reason="error", error="the model cannot be reached", inputs=1)
    await wait_status(host, commission.id, "failed")
    await agents.settle()
    await wait_until(lambda: agents.running == [], what="the session being released")
    monkeypatch.setattr(RecordingRuntime, "prompt", taken_at_once)
    monkeypatch.setattr(RecordingRuntime, "steer", goes_away)
    await agents.tell(commission.id, "go on")
    await wait_until(lambda: agents.running == [], what="the session being released again")
    await agents.settle()

    # Its words are in the conversation; what came after them could not be sent.
    assert untold(agents, commission.id) == ["use blue"]


@pytest.mark.parametrize("over", ["refused", "failed", "stopped"])
async def test_an_answer_that_waits_to_be_handed_over_is_kept_with_what_follows_where_the_session_goes(
    hosts, tmp_path, monkeypatch, over
):
    """A session is set up with words, an answer and more words to pass on; as the user is asked about the answer, it is over."""
    host, runtimes = _recording_host(hosts, tmp_path)
    agents = host.task_agents
    prompt, check = RecordingRuntime.prompt, agents._permissions.check
    asked, answered = asyncio.Event(), asyncio.Event()

    async def said_meanwhile(self: Any, session_id: str, text: str, **options: Any) -> None:
        await prompt(self, session_id, text, **options)
        if len(self.sent) == 1:
            await to_be_said(agents, session_id, "keep the logo")
            await to_be_said(agents, session_id, '[answer from "build"] It is under dist/.', kind="asked")
            await to_be_said(agents, session_id, "use blue")

    async def the_user_takes_a_while(owner: str, category: str, **how: Any) -> Any:
        if getattr(how.get("scope"), "resource", None) == "receive_answer" and not asked.is_set():
            asked.set()
            await answered.wait()
        return await check(owner, category, **how)

    monkeypatch.setattr(RecordingRuntime, "prompt", said_meanwhile)
    monkeypatch.setattr(agents._permissions, "check", the_user_takes_a_while)
    commission = await _filed(host, "tidy the desktop")
    starting = asyncio.ensure_future(agents.submit(commission))
    await asyncio.wait_for(asked.wait(), 10)
    (runtime,) = runtimes
    runtime.keeps_a_record = True
    if over == "refused":
        runtime.say(commission.id, "error", command="prompt", message="busy", serial=runtime.serials[0])
    elif over == "failed":
        runtime.say(commission.id, "taken", inputs=1)
        runtime.say(commission.id, "taken", inputs=2)
        runtime.say(commission.id, "ended", reason="error", error="the model cannot be reached", inputs=2)
    else:
        await host.abort(commission.id)
    await wait_status(host, commission.id, "cancelled" if over == "stopped" else "failed")
    await wait_until(lambda: agents.running == [], what="the session being released")
    answered.set()
    await starting
    await agents.settle()
    # Nothing is sent to a session that is gone.
    assert [said for _kind, _session, said in runtime.sent[1:]] == ["keep the logo"]
    if over == "stopped":
        assert untold(agents, commission.id) == []
        return

    assert await agents.tell(commission.id, "go on")
    await wait_until(lambda: len(runtime.sent) == 3, what="the commission being taken up again")
    said = runtime.sent[-1][2]
    order = [*(["keep the logo"] if over == "refused" else []), "It is under dist/.", "use blue", "go on"]
    assert [said.count(text) for text in order] == [1] * len(order), said
    assert sorted(order, key=said.index) == order and ("keep the logo" in said) is (over == "refused")


async def test_what_cannot_be_handed_over_as_a_session_is_set_up_waits_while_that_is_open(hosts, tmp_path, monkeypatch):
    host, runtimes = _recording_host(hosts, tmp_path)
    agents = host.task_agents
    prompt = RecordingRuntime.prompt

    async def said_meanwhile(self: Any, session_id: str, text: str, **options: Any) -> None:
        await prompt(self, session_id, text, **options)
        await to_be_said(agents, session_id, "one", "two")
        # It asks its user something before they go out.
        agents._sessions[session_id].awaiting_prompt = True

    monkeypatch.setattr(RecordingRuntime, "prompt", said_meanwhile)
    commission = await _filed(host, "tidy the desktop")
    assert await agents.submit(commission)
    assert untold(agents, commission.id) == ["one", "two"] and len(runtimes[0].sent) == 1


@pytest.mark.parametrize("sends", [True, False], ids=["it-is-sent", "it-cannot-be-sent"])
@pytest.mark.parametrize("fails", ["_looked", "_fail"], ids=["read", "written"])
@pytest.mark.parametrize("handed", [True, False], ids=["the-agent-refused-one", "none-was-handed"])
async def test_what_waited_behind_a_failed_turn_goes_on_where_the_end_cannot_be_acted_on(
    hosts, tmp_path, monkeypatch, handed, fails, sends
):
    """The ledger cannot be read, or the failure not written: the commission stays at work, and what waited is not left lying."""
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    agents = host.task_agents
    acts, steer, tried, put_back = getattr(agents, fails), RecordingRuntime.steer, [], []

    async def locked(*_args: Any, **how: Any) -> Any:
        tried.append(how)
        raise RuntimeError("the ledger is locked")

    async def noted(wakes: Any, **_how: Any) -> None:
        put_back.extend(wakes)

    async def goes_away(self: Any, session_id: str, text: str, **options: Any) -> None:
        if text == "three" and tried:
            raise RuntimeError("the runtime went away")
        await steer(self, session_id, text, **options)

    runtime.say(commission.id, "taken", inputs=1)
    for text in ("one", "two"):
        assert await agents.tell(commission.id, text)
    assert await agents.tell(commission.id, "three", human=False)
    # What a wake request brought is not kept by its text: the request waits again.
    session = agents._sessions[commission.id]
    await agents._send(runtime, session, "steer", "the build is stale", human=False, wakes=[7])
    before = len(runtime.sent)
    monkeypatch.setattr(agents, fails, locked)
    monkeypatch.setattr(agents, "_put_back", noted)
    if not sends:
        monkeypatch.setattr(RecordingRuntime, "steer", goes_away)
        # (Long enough for the ledger to be let go of below, before all tries are through.)
        monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.3,))
    # "one" is what the agent was handed, and refused.
    runtime.say(
        commission.id, "ended", reason="error", error="the service is busy",
        inputs=2 if handed else 1, open_inputs=[2] if handed else [],
    )
    await wait_until(lambda: tried, what="the ledger being asked")
    if not sends:
        # (The ledger can be read again by the time it is taken up.)
        await wait_until(lambda: len(runtime.sent) >= before + 2, what="what waited being sent on")
        monkeypatch.setattr(agents, fails, acts)
    await wait_until(lambda: len(runtime.sent) == before + 3, what="all that waited being said")
    await agents.settle()
    monkeypatch.setattr(agents, fails, acts)
    assert (await host.ledger.get(commission.id)).status == "working" and session.closing is not sends
    assert put_back == [7]
    if not sends:
        # What cannot be sent after a few tries takes the commission up again, in a session of its own.
        ((kind, _session, said),) = runtime.sent[-1:]
        assert (kind, runtime.closed) == ("prompt", [commission.id]) and said.endswith("\n\none\n\ntwo\n\nthree")
        return
    # All that the session did not take is sent there once more, in the order it was said.
    again = ["one", "two", "three"]
    assert [said for _kind, _session, said in runtime.sent[before:]] == again
    # And no third time.
    monkeypatch.setattr(agents, fails, locked)
    runtime.say(commission.id, "ended", reason="error", error="the service is busy", inputs=8, open_inputs=[6, 7, 8])
    await agents.settle()
    monkeypatch.setattr(agents, fails, acts)
    assert len(runtime.sent) == before + 3 and untold(host, commission.id) == again

    said = await _fails_and_goes_on(host, runtime, commission.id, inputs=8)
    assert said.endswith("\n\none\n\ntwo\n\nthree\n\ngo on")


async def test_what_was_said_while_a_session_was_set_up_is_kept_where_it_cannot_be_sent(hosts, tmp_path, monkeypatch):
    prompt, steer = RecordingRuntime.prompt, RecordingRuntime.steer
    host, runtimes = _recording_host(hosts, tmp_path)

    async def said_meanwhile(self: Any, session_id: str, text: str, **options: Any) -> None:
        await prompt(self, session_id, text, **options)
        if len(self.sent) == 1:
            for note in ("one", "two", "three"):
                assert await host.task_agents.tell(session_id, note)

    async def goes_away(self: Any, session_id: str, text: str, **options: Any) -> None:
        if text == "two":
            raise RuntimeError("the runtime went away")
        await steer(self, session_id, text, **options)

    monkeypatch.setattr(RecordingRuntime, "prompt", said_meanwhile)
    monkeypatch.setattr(RecordingRuntime, "steer", goes_away)
    commission = await _filed(host, "tidy the desktop")
    await host.task_agents.submit(commission)
    await wait_status(host, commission.id, "failed")
    await host.task_agents.settle()
    await wait_until(lambda: host.task_agents.running == [], what="the session being released")

    # The first went out and is not known to be taken, the second could not be sent, the third was not tried.
    assert untold(host, commission.id) == ["one", "two", "three"]


async def _once(commission_id: str, ask: Any) -> str:
    return "once"


async def _uses_the_browser(host: Any, commission_id: str) -> None:
    """Leave a commission with an active desktop run grant, browser commission grant, and browser lease."""
    host.permissions.set_asker(_once)
    assert (await host.permissions.check(commission_id, "keyboard_mouse")).allow
    assert (await host.permissions.check(commission_id, "browser")).allow
    assert await asyncio.wait_for(host.leases.acquire("browser", commission_id), 5) is None
    assert host.permissions.run_grants(commission_id) == {("keyboard_mouse", None)}
    assert host.permissions.session_grants(commission_id) == {("browser", None)}


async def _status(host: Any, commission_id: str) -> str:
    await host.task_agents.settle()
    return (await host.ledger.get(commission_id)).status


@pytest.mark.parametrize(
    ("ending", "status"),
    [
        ({"reason": "completed", "inputs": 1, "text": "tidied"}, "done"),
        ({"reason": "aborted", "inputs": 1}, "cancelled"),
        ({"reason": "error", "inputs": 1, "error": "the model cannot be reached"}, "failed"),
    ],
)
async def test_a_run_that_ends_lets_go_of_the_browser_and_of_what_was_allowed_once(hosts, tmp_path, ending, status):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    await _uses_the_browser(host, commission.id)

    runtime.say(commission.id, "ended", **ending)

    assert await _status(host, commission.id) == status
    assert host.leases.occupied() == {}
    assert host.permissions.run_grants(commission.id) == frozenset()
    assert host.permissions.session_grants(commission.id) == frozenset()


@pytest.mark.parametrize(
    ("event", "said", "detail", "reason"),
    [
        # Stopped on an error that names nothing.
        ({"kind": "ended", "reason": "error", "inputs": 1}, "run", "", "the run failed"),
        ({"kind": "ended", "reason": "error", "inputs": 1, "error": "the model cannot be reached"},
         "run", "the model cannot be reached", "the model cannot be reached"),
        # Its work was refused: none of it was taken, so it did not start.
        ({"kind": "error", "command": "prompt", "message": "the session is busy"},
         "start", "the session is busy", "the session is busy"),
        # Refused without a word: the host's own fallback is for the record only.
        ({"kind": "error", "command": "prompt"}, "start", "", "the runtime rejected the command"),
        # The provider refused the key, or the account has nothing left: told as
        # that, in plain words, for the user to fix; the error still follows.
        ({"kind": "ended", "reason": "error", "inputs": 1, "error": KEY_REFUSED},
         "model_key", KEY_REFUSED, KEY_REFUSED),
        ({"kind": "ended", "reason": "error", "inputs": 1, "error": QUOTA_USED_UP},
         "model_quota", QUOTA_USED_UP, QUOTA_USED_UP),
        # Refused before any of it was taken: the same, not "could not start".
        ({"kind": "error", "command": "prompt", "message": KEY_REFUSED}, "model_key", KEY_REFUSED, KEY_REFUSED),
        # A rate limit is not one of them.
        ({"kind": "ended", "reason": "error", "inputs": 1, "error": RATE_LIMITED}, "run", RATE_LIMITED, RATE_LIMITED),
    ],
)
async def test_how_a_run_failed_is_told_to_her_in_english_shown_in_her_language_and_kept_as_it_was(hosts, tmp_path, event, said, detail, reason):
    # A key of the user's own: a refused key or an empty account is theirs to fix.
    host, runtimes = _recording_host(hosts, tmp_path, task_agent_model=_own_key_model)
    commission = await _filed(host, "tidy the desktop", lang="ja")
    assert await host.task_agents.submit(commission)
    runtime = runtimes[0]
    assert runtime.sent[-1][:2] == ("prompt", commission.id)

    event = dict(event)
    runtime.say(commission.id, event.pop("kind"), **event)

    failed = await wait_status(host, commission.id, "failed")
    assert failed.status_reason == reason
    told, shown = _failed(said, "ja", detail)
    (report,) = await outbox(host, "task_result")
    assert report.payload["summary"] == told == failed.result_summary
    assert report.payload["text"] == shown
    # Nothing of the English record reaches her when the error named nothing.
    if not detail:
        assert reason not in report.payload["summary"]


@pytest.mark.parametrize("error", [KEY_REFUSED, QUOTA_USED_UP])
@pytest.mark.parametrize("how", ["the run ended", "the prompt was refused"])
async def test_with_the_free_key_a_refused_key_or_empty_account_is_told_as_it_came(hosts, tmp_path, error, how):
    # The built-in free key (``fake_model``): there is no key or account of
    # the user's to fix, so nothing tells them to, however the failure came.
    host, runtimes = _recording_host(hosts, tmp_path)
    commission = await _filed(host, "tidy the desktop", lang="zh")
    assert await host.task_agents.submit(commission)

    if how == "the run ended":
        runtimes[0].say(commission.id, "ended", reason="error", inputs=1, error=error)
        said = "run"
    else:
        runtimes[0].say(commission.id, "error", command="prompt", message=error)
        said = "start"

    await wait_status(host, commission.id, "failed")
    told, shown = _failed(said, "zh", error)
    (report,) = await outbox(host, "task_result")
    assert (report.payload["summary"], report.payload["text"]) == (told, shown)


async def test_work_refused_after_some_was_taken_is_said_to_have_stopped_partway(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission = await _filed(host, "tidy the desktop", lang="zh")
    assert await host.task_agents.submit(commission)
    # As when an answer went to it after its work: two texts sent, the second refused.
    was_sent(host.task_agents._sessions[commission.id], 2)

    runtimes[0].say(commission.id, "error", command="prompt", message="the session is busy")

    await wait_status(host, commission.id, "failed")
    told, shown = _failed("run", "zh", "the session is busy")
    (report,) = await outbox(host, "task_result")
    assert (report.payload["summary"], report.payload["text"]) == (told, shown)


@pytest.mark.parametrize(("refused", "said"), [("prompt", "start"), ("steer", "run")])
async def test_a_start_that_fails_once_its_work_went_through_is_said_to_have_stopped_partway(
    hosts, tmp_path, monkeypatch, refused, said
):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission = await _filed(host, "tidy the desktop", lang="zh")
    told, steered = RecordingRuntime.prompt, RecordingRuntime.steer

    async def prompt(self: Any, session_id: str, text: str, *, opening: bool = False, serial: int | None = None) -> None:
        if refused == "prompt":
            raise RuntimeError("the runtime went away")
        await told(self, session_id, text, opening=opening, serial=serial)
        # Passed on while the work was on its way: sent after it.
        await to_be_said(host, commission.id, "the downloads too")

    async def steer(self: Any, session_id: str, text: str, *, serial: int | None = None) -> None:
        if refused == "steer":
            raise RuntimeError("the runtime went away")
        await steered(self, session_id, text, serial=serial)

    monkeypatch.setattr(RecordingRuntime, "prompt", prompt)
    monkeypatch.setattr(RecordingRuntime, "steer", steer)
    await host.task_agents.submit(commission)

    failed = await wait_status(host, commission.id, "failed")
    assert failed.status_reason == "the task agent could not be started: the runtime went away"
    assert [kind for kind, _session, _text in runtimes[0].sent] == (["prompt"] if refused == "steer" else [])
    told, shown = _failed(said, "zh", "the runtime went away")
    (report,) = await outbox(host, "task_result")
    assert (report.payload["summary"], report.payload["text"]) == (told, shown)


async def test_a_session_closed_under_a_commission_that_goes_on_ends_its_run_too(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    await _uses_the_browser(host, commission.id)

    # A runtime with nothing to do closes its idle sessions.
    runtime.say(commission.id, "ended", reason="closed")

    # The commission did not end, so nothing but the end of the run lets go;
    # the browser's commission grant stays for the rest of this commission.
    assert await _status(host, commission.id) == "working"
    assert host.leases.occupied() == {}
    assert host.permissions.run_grants(commission.id) == frozenset()
    assert host.permissions.session_grants(commission.id) == {("browser", None)}


async def test_a_lead_whose_run_ended_while_its_task_agent_works_leaves_the_browser_to_it(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    lead, runtime = await _started(host, runtimes)
    child, _created = await host.ledger.create(
        lanlan_name="Lan",
        title="look up trains",
        dispatch_text="look up trains",
        source="task_agent",
        route="task_agent",
        parent_id=lead.id,
        name="agent-1",
    )
    await host.ledger.transition(child.id, "working")
    await _uses_the_browser(host, lead.id)
    assert (await host.permissions.check(child.id, "keyboard_mouse")).allow
    assert (await host.permissions.check(child.id, "browser")).allow
    assert await asyncio.wait_for(host.leases.acquire("browser", child.id), 5) is None

    runtime.say(lead.id, "ended", reason="completed", inputs=1, text="waiting for the trains")

    # Not done: its task agent's result starts its next run. Its own hold on
    # the browser and its own run approval end with its run; the task agent's
    # and the shared browser commission grant stay.
    assert await _status(host, lead.id) == "working"
    held = host.leases.holder("browser")
    assert (held.team, held.members) == (lead.id, {child.id})
    assert host.permissions.run_grants(lead.id) == frozenset()
    assert host.permissions.run_grants(child.id) == {("keyboard_mouse", None)}
    assert host.permissions.session_grants(lead.id) == {("browser", None)}


async def test_the_end_of_a_run_that_another_run_follows_lets_go_of_nothing(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    await _uses_the_browser(host, commission.id)
    # Said to it once its run had taken its work: that starts another run,
    # which may be at work in the browser by the time the first one's end is handled.
    assert await host.task_agents.tell(commission.id, "also dust the shelf")
    assert [command for command, _session, _text in runtime.sent] == ["prompt", "steer"]

    runtime.say(commission.id, "ended", reason="completed", inputs=1, text="tidied")

    assert await _status(host, commission.id) == "working"
    assert host.leases.occupied() == {"browser": commission.id}
    assert host.permissions.run_grants(commission.id) == {("keyboard_mouse", None)}
    assert host.permissions.session_grants(commission.id) == {("browser", None)}

    # The run that took both texts is the one whose end lets go.
    runtime.say(commission.id, "ended", reason="completed", inputs=2, text="tidied and dusted")

    assert await _status(host, commission.id) == "done"
    assert host.leases.occupied() == {}
    assert host.permissions.run_grants(commission.id) == frozenset()
    assert host.permissions.session_grants(commission.id) == frozenset()


async def test_a_run_that_ended_with_a_question_has_to_be_allowed_again_in_the_next(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)
    await _uses_the_browser(host, commission.id)

    runtime.say(commission.id, "report", status="waiting", summary="Which shelf?")
    # The user gets the browser back to answer with.
    assert await _status(host, commission.id) == "waiting_user"
    assert host.leases.occupied() == {}
    runtime.say(commission.id, "ended", reason="completed", inputs=1, text="")

    # Desktop's run grant ends with the run; the browser's commission grant stays so
    # the commission does not ask again when the next run continues.
    assert await _status(host, commission.id) == "waiting_user"
    assert host.permissions.run_grants(commission.id) == frozenset()
    assert host.permissions.session_grants(commission.id) == {("browser", None)}


async def test_a_task_agent_model_is_taken_to_see_pictures_unless_it_is_known_not_to(hosts, tmp_path):
    current = {"model": "vision-9", "base_url": "http://127.0.0.1:9/v1", "api_key": "test-key"}

    async def model() -> dict[str, Any]:
        return dict(current)

    host, runtimes = _recording_host(hosts, tmp_path, task_agent_model=model)
    await host.model_capabilities.note_images_refused("http://127.0.0.1:9/v1", "text-only")

    _first, runtime = await _started(host, runtimes)
    # The other model, its address written with a slash at the end this time.
    current.update(model="text-only", base_url="http://127.0.0.1:9/v1/")
    await _started(host, runtimes, "water the plants")

    assert [(spec.model.model, spec.model.supports_images) for spec in runtime.specs] == [
        ("vision-9", True),
        ("text-only", False),
    ]


@pytest.mark.parametrize(("says", "refusal_noted"), [(False, False), (True, True)])
async def test_what_the_model_configuration_says_about_pictures_is_taken_as_it_is(
    hosts, tmp_path, says, refusal_noted
):
    async def model() -> dict[str, Any]:
        return {"model": "fake-model", "api_key": "test-key", "supports_images": says}

    host, runtimes = _recording_host(hosts, tmp_path, task_agent_model=model)
    if refusal_noted:
        await host.model_capabilities.note_images_refused(None, "fake-model")

    _commission, runtime = await _started(host, runtimes)

    # No, though nothing is known against the model; yes, though a refusal was noted.
    assert runtime.specs[0].model.supports_images is says


async def test_not_being_able_to_look_the_model_up_counts_as_seeing_pictures(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)

    async def broken(base_url: Any, model: Any) -> bool:
        raise OSError("the disk is gone")

    host.model_capabilities.sees_images = broken

    commission, runtime = await _started(host, runtimes)

    assert runtime.specs[0].model.supports_images is True
    assert await _status(host, commission.id) == "working"


async def test_with_nothing_to_serve_a_task_agent_gets_the_gateway_all_the_same_and_no_rule_for_screenshots(
    hosts, tmp_path
):
    host, runtimes = _recording_host(hosts, tmp_path)

    commission, runtime = await _started(host, runtimes)

    (spec,) = runtime.specs
    # Its session keeps the tools it is opened with: what is installed or switched on while
    # the session lasts is reached through the gateway's two.
    assert host.gateway.started and spec.gateway is not None
    assert spec.gateway.url == host.gateway.url
    assert host.gateway._by_commission[commission.id].token == spec.gateway.token
    assert (spec.image_retention, spec.image_pools) == ({}, {})


class _ScreenTools:
    """Built-in tools: two that hand screenshots back, one that does not, and one that is switched off."""

    def available(self) -> list[Any]:
        from nekopower.host.capabilities import builtin_tool

        def tool(group: str, name: str, **kwargs: Any) -> Any:
            return builtin_tool(group, {"name": name, "description": f"The {name} tool."}, **kwargs)

        return [
            tool("keyboard_mouse", "computer", needs_images=True),
            tool("browser", "browser_take_snapshot"),
            tool("browser", "browser_take_screenshot", needs_images=True),
            tool("browser", "browser_record", needs_images=True, available=False, unavailable_reason="switched off"),
        ]

    async def run(self, capability: Any, *, commission_id: str, arguments: dict[str, Any]) -> Any:
        raise AssertionError("no tool is called in these tests")

    async def released(self, group: str, commission_id: str) -> None:
        return None


@pytest.mark.parametrize("sees_pictures", [True, False])
async def test_the_spec_and_the_gateway_token_agree_on_pictures_and_screenshots_are_kept_by_group(
    hosts, tmp_path, monkeypatch, sees_pictures
):
    import config.nekopower_settings as settings

    monkeypatch.setattr(settings, "TASK_AGENT_SCREENSHOTS_KEPT", 5)
    host, runtimes = _recording_host(hosts, tmp_path, builtins=_ScreenTools())

    async def no_listener() -> str:
        # No session is opened in this test, so nothing has to listen.
        return "http://127.0.0.1:1/mcp"

    host.gateway.start = no_listener
    if not sees_pictures:
        await host.model_capabilities.note_images_refused(None, "fake-model")

    commission, runtime = await _started(host, runtimes)

    (spec,) = runtime.specs
    grant = host.gateway._by_commission[commission.id]
    assert spec.model.supports_images is sees_pictures
    assert grant.supports_images is sees_pictures
    assert (spec.gateway.url, spec.gateway.token) == ("http://127.0.0.1:1/mcp", grant.token)
    # Every tool that hands screenshots back is kept that many of; a tool
    # without pictures has no rule. One that is switched off right now has
    # the rule all the same: switched on while the task agent works, it is
    # reached through the gateway's call tool, whose results have the rule
    # too. All of them are counted together: that many screenshots stay in
    # the context, whichever tools they came from.
    assert spec.image_retention == {
        "computer": 5,
        "browser_take_screenshot": 5,
        "browser_record": 5,
        "capability_call": 5,
    }
    assert set(spec.image_pools) == set(spec.image_retention) and len(set(spec.image_pools.values())) == 1


async def test_screenshots_are_limited_for_a_task_agent_that_started_before_any_picture_tool_could_be_called(
    hosts, tmp_path
):
    class NothingReadyYet(_ScreenTools):
        """The application has just started: the switches are still being checked."""

        def available(self) -> list[Any]:
            from dataclasses import replace

            return [replace(item, available=False, unavailable_reason="not checked yet") for item in super().available()]

    host, runtimes = _recording_host(hosts, tmp_path, builtins=NothingReadyYet())
    _commission, runtime = await _started(host, runtimes)

    (spec,) = runtime.specs
    # Nothing could be called, so the task agent got no gateway at all; yet
    # what it may be handed later (through the call tool, once a switch is
    # on) is limited from the start.
    assert spec.image_retention["capability_call"] == spec.image_retention["computer"] > 0


def test_screenshots_fetched_through_the_call_tool_do_not_pile_up_in_the_context():
    from nekopower.host.gateway import CALL_TOOL
    from nekopower.host.task_agents import TaskAgentManager
    from nekopower.runtime.context import Row, retain_recent_images
    from nekopower.runtime.loop.messages import ImageContent, TextContent, ToolResultMessage

    screen = SimpleNamespace(tool_name="computer", needs_images=True, group="keyboard_mouse")
    plain = SimpleNamespace(tool_name="weather", needs_images=False, group=None)
    page = SimpleNamespace(tool_name="browser_take_screenshot", needs_images=True, group="browser")
    retention, pools = TaskAgentManager._image_retention([screen, page, plain])
    kept_at_most = retention[CALL_TOOL]
    assert retention == {"computer": kept_at_most, "browser_take_screenshot": kept_at_most, CALL_TOOL: kept_at_most}

    def shot(tool: str, number: int) -> Row:
        message = ToolResultMessage(
            tool_call_id=f"call-{number}",
            tool_name=tool,
            content=[TextContent(text=f"shot {number}"), ImageContent(data="aGk=", mime_type="image/jpeg")],
        )
        return Row(f"entry-{number}", "message", message)

    # Screenshots of the desktop, of a page, and some taken through the call
    # tool instead of calling the tools by their names: the newest stay,
    # that many in all. (What one may weigh is set for that many.)
    names = [CALL_TOOL, "computer", "browser_take_screenshot"]
    rows = [shot(names[number % 3], number) for number in range(kept_at_most * 3 + 1)]
    kept = retain_recent_images(rows, retention, pools)
    assert kept is not None
    with_picture = [row.entry_id for row in kept if any(isinstance(block, ImageContent) for block in row.message.content)]
    assert with_picture == [f"entry-{number}" for number in range(kept_at_most * 2 + 1, kept_at_most * 3 + 1)]

    # With no tool that hands pictures back there is nothing to limit.
    assert TaskAgentManager._image_retention([plain]) == ({}, {})


def test_three_screenshots_of_a_group_stay_in_a_task_agents_context():
    from config.nekopower_settings import TASK_AGENT_SCREENSHOTS_KEPT

    assert TASK_AGENT_SCREENSHOTS_KEPT == 3


async def test_a_model_found_to_take_no_pictures_is_remembered_for_the_task_agents_started_later(hosts, tmp_path):
    host, runtimes = _recording_host(hosts, tmp_path)
    first, runtime = await _started(host, runtimes)

    runtime.say(first.id, "model_capability", supports_images=False)
    await host.task_agents.settle()

    assert await host.model_capabilities.sees_images(None, "fake-model") is False
    assert [event.payload for event in await _events(host, first.id, "model_capability")] == [
        {"supports_images": False}
    ]
    await _started(host, runtimes, "water the plants")
    assert [spec.model.supports_images for spec in runtime.specs] == [True, False]


async def test_a_model_found_to_take_no_pictures_loses_the_picture_tools_in_the_session_that_found_it_out(
    hosts, tmp_path
):
    host, runtimes = _recording_host(hosts, tmp_path, builtins=_ScreenTools())

    async def no_listener() -> str:
        return "http://127.0.0.1:1/mcp"

    host.gateway.start = no_listener
    commission, runtime = await _started(host, runtimes)
    grant = host.gateway._by_commission[commission.id]
    assert grant.supports_images is True
    loaded = await host.gateway.call_tool(grant, "capability_search", {"group": "desktop"})
    assert loaded["isError"] is False and '"name": "computer"' in loaded["content"][0]["text"]

    runtime.say(
        commission.id, "model_capability", supports_images=False, reason="This model does not support image input."
    )
    await host.task_agents.settle()

    # Its screenshots no longer reach the model: it would go on clicking a screen it cannot see.
    # Having loaded the group does not keep the tool for it, and the group cannot be loaded again.
    assert grant.supports_images is False
    again = await host.gateway.call_tool(grant, "capability_search", {"group": "desktop"})
    assert again["isError"] is True
    assert again["content"][0]["text"].startswith("The desktop tools work from pictures")
    refused = await host.gateway.call_tool(grant, "computer", {"action": "click", "x": 1, "y": 1})
    assert refused["isError"] is True
    assert refused["content"][0]["text"].startswith("computer works from pictures, and the model in use does not take pictures")
    # A commission that is not under way has no token to change.
    host.gateway.images_refused("no-such-commission")
    # What the provider said is kept with what is remembered.
    told = await host.model_capabilities.describe(None, "fake-model")
    assert (told["sees"], told["source"], told["reason"]) == (False, "refused", "This model does not support image input.")


async def test_pictures_refused_for_what_they_were_end_the_pictures_of_the_session_and_nothing_is_remembered(
    hosts, tmp_path
):
    host, runtimes = _recording_host(hosts, tmp_path, builtins=_ScreenTools())

    async def no_listener() -> str:
        return "http://127.0.0.1:1/mcp"

    host.gateway.start = no_listener
    commission, runtime = await _started(host, runtimes)
    grant = host.gateway._by_commission[commission.id]

    runtime.say(
        commission.id,
        "model_capability",
        supports_images=False,
        reason="The image format image/bmp is not supported",
        lasting=False,
    )
    await host.task_agents.settle()

    # This session goes without pictures, so it loses the tools that work from them.
    assert grant.supports_images is False
    # The model is not written down: a format, a size, a number of pictures says nothing about it.
    assert await host.model_capabilities.sees_images(None, "fake-model") is True
    assert not (tmp_path / "nekopower" / "model_capabilities.json").exists()


async def test_what_is_remembered_is_the_model_the_session_was_started_with(hosts, tmp_path):
    current = {"model": "vision-9", "base_url": "http://127.0.0.1:9/v1/", "api_key": "test-key"}

    async def model() -> dict[str, Any]:
        return dict(current)

    host, runtimes = _recording_host(hosts, tmp_path, task_agent_model=model)
    commission, runtime = await _started(host, runtimes)
    # The user switches to another model while the task agent works.
    current.update(model="other-model", base_url="http://127.0.0.1:10/v1")

    runtime.say(commission.id, "model_capability", supports_images=False)
    await host.task_agents.settle()

    assert await host.model_capabilities.sees_images("http://127.0.0.1:9/v1", "vision-9") is False
    assert await host.model_capabilities.sees_images("http://127.0.0.1:10/v1", "other-model") is True
    saved = json.loads((tmp_path / "nekopower" / "model_capabilities.json").read_text(encoding="utf-8"))
    assert list(saved["models"]) == ["http://127.0.0.1:9/v1|vision-9"]


@pytest.mark.parametrize("fields", [{"supports_images": True}, {}])
async def test_an_event_that_does_not_say_pictures_were_refused_is_not_remembered(hosts, tmp_path, fields):
    host, runtimes = _recording_host(hosts, tmp_path)
    commission, runtime = await _started(host, runtimes)

    runtime.say(commission.id, "model_capability", **fields)
    await host.task_agents.settle()

    assert await host.model_capabilities.sees_images(None, "fake-model") is True
    assert not (tmp_path / "nekopower" / "model_capabilities.json").exists()


async def test_a_refused_picture_is_learned_from_and_the_next_task_agent_gets_no_picture_tool(hosts, tmp_path):
    from PIL import Image

    workdir = tmp_path / "desk"
    workdir.mkdir()
    Image.new("RGB", (4, 4), (200, 30, 30)).save(workdir / "shot.png", format="PNG")
    first = ScriptedLLM(
        [
            [call("read_image", {"file_path": "shot.png"}), finish("tool_calls")],
            # The request that carries the picture is refused for it, and sent again without.
            [RuntimeError("Invalid content type. image_url is only supported by certain models.")],
            [call("report", {"status": "ready", "summary": "a red square"}, "c2"), finish("tool_calls")],
        ]
    )
    second = ScriptedLLM([_report("ready", "nothing to look at")])
    models = iter([first, second])
    specs: list[Any] = []

    def pick(spec: Any) -> ScriptedLLM:
        specs.append(spec)
        return next(models)

    host = _host(hosts, tmp_path, pick)

    one = await _filed(host, "look at shot.png", workdir=str(workdir))
    await host.task_agents.submit(one)
    done = await wait_status(host, one.id, "done")

    assert done.result_summary == "a red square"
    assert len(first.requests) == 3
    learned = await _events(host, one.id, "model_capability")
    assert [event.payload["supports_images"] for event in learned] == [False]
    assert await host.model_capabilities.sees_images(None, "fake-model") is False

    two = await _filed(host, "look at it again", workdir=str(workdir))
    await host.task_agents.submit(two)
    await wait_status(host, two.id, "done")

    def offered(llm: ScriptedLLM) -> set[str]:
        return {tool["function"]["name"] for tool in llm.overrides[0]["tools"]}

    assert [spec.model.supports_images for spec in specs] == [True, False]
    assert "read_image" in offered(first) and "read_image" not in offered(second)


# ---------------------------------------------------------------------------
# Where a commission's session is kept
# ---------------------------------------------------------------------------


def _sessions(root: Path) -> Path:
    return root / "nekopower" / "task_agents" / "projects" / "_daily" / "sessions"


async def test_where_the_session_is_kept_is_recorded_when_the_commission_is_taken_up(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))

    receipt = await _dispatch(host, "tidy the desktop")
    done = await wait_status(host, receipt.commission_id, "done")

    assert Path(done.session_dir) == _sessions(tmp_path) / receipt.commission_id
    assert done.workdir is not None
    assert Path(done.workdir).parent == tmp_path / "nekopower" / "workspaces" / "_default" / "tasks"


async def test_a_commission_taken_up_before_the_data_root_moved_goes_on_in_the_session_it_had(hosts, tmp_path):
    import shutil

    old_root, new_root = tmp_path / "old", tmp_path / "new"
    old = _host(hosts, old_root, ScriptedLLM([_report("blocked", "the camera drive is not connected")]))
    receipt = await _dispatch(old, "sort the photos on the camera drive")
    await wait_status(old, receipt.commission_id, "blocked")
    await wait_until(lambda: old.task_agents.running == [], what="the session being released")
    hosts.remove(old)
    await old.shutdown()

    # The storage location is moved: the ledger goes along, the sessions stay where they are.
    (new_root / "nekopower").mkdir(parents=True)
    for name in ("ledger.db", "ledger.db-wal"):
        if (old_root / "nekopower" / name).exists():
            shutil.copy2(old_root / "nekopower" / name, new_root / "nekopower" / name)
    resumed = ScriptedLLM([_report("ready", "sorted after all")])
    new = _host(hosts, new_root, resumed)

    assert await new.task_agents.tell(receipt.commission_id, "the camera drive is E: now") is True
    done = await wait_status(new, receipt.commission_id, "done")

    assert done.result_summary == "sorted after all"
    # It went on where it was: the model was shown what had been said before the move ...
    assert any(message.get("role") == "assistant" for message in resumed.requests[0])
    started = await _events(new, receipt.commission_id, "started")
    assert [event.payload["resumed"] for event in started] == [False, True]
    # ... in the session it had, not in an empty one below the new root.
    assert Path(done.session_dir) == _sessions(old_root) / receipt.commission_id
    assert not (new_root / "nekopower" / "task_agents").exists()


async def test_a_commission_taken_up_before_the_place_was_recorded_is_found_by_its_working_directory(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))
    elsewhere = tmp_path / "moved-from" / "sessions"
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort", dispatch_text="sort the photos", source="dispatch", route="task_agent"
    )
    # As an earlier build left it: the working directory on record, the session directory not.
    await host.ledger.update(commission.id, workdir=str(elsewhere / commission.id / "work"))
    kept = await host.ledger.get(commission.id)
    assert kept.session_dir is None
    assert host.task_agents._session_dir_of(kept) == elsewhere / commission.id

    # A working directory that is not the default one of its own session says nothing of it.
    await host.ledger.update(commission.id, workdir=str(elsewhere / "another-commission" / "work"))
    assert host.task_agents._session_dir_of(await host.ledger.get(commission.id)) == _sessions(tmp_path) / commission.id
    await host.ledger.update(commission.id, workdir=str(tmp_path / "a project of the user"))
    assert host.task_agents._session_dir_of(await host.ledger.get(commission.id)) == _sessions(tmp_path) / commission.id
    # And one that is on record is taken at its word.
    await host.ledger.update(commission.id, session_dir=str(tmp_path / "recorded"))
    assert host.task_agents._session_dir_of(await host.ledger.get(commission.id)) == tmp_path / "recorded"


async def test_a_data_folder_moved_by_hand_takes_its_sessions_along(hosts, tmp_path):
    import shutil

    old_root, new_root = tmp_path / "old", tmp_path / "new"
    old = _host(hosts, old_root, ScriptedLLM([_report("blocked", "the camera drive is not connected")]))
    receipt = await _dispatch(old, "sort the photos on the camera drive")
    blocked = await wait_status(old, receipt.commission_id, "blocked")
    await wait_until(lambda: old.task_agents.running == [], what="the session being released")
    hosts.remove(old)
    await old.shutdown()
    # What the task agent had got done so far, in its isolated ad-hoc working directory.
    assert blocked.workdir is not None
    workdir_name = Path(blocked.workdir).name
    (Path(blocked.workdir) / "sorted so far.txt").write_text("IMG_0001", encoding="utf-8")

    # Not through the storage settings: the user moves the whole folder and points the application at it.
    shutil.move(str(old_root), str(new_root))
    resumed = ScriptedLLM([_report("ready", "sorted after all")])
    new = _host(hosts, new_root, resumed)

    assert await new.task_agents.tell(receipt.commission_id, "the camera drive is E: now") is True
    done = await wait_status(new, receipt.commission_id, "done")

    assert done.result_summary == "sorted after all"
    # The sessions came along. The place on record is where they used to be: taken at its word, it would
    # have been made anew, empty, and the commission begun from nothing.
    assert any(message.get("role") == "assistant" for message in resumed.requests[0])
    started = await _events(new, receipt.commission_id, "started")
    assert [event.payload["resumed"] for event in started] == [False, True]
    # Where it is kept now is what is on record from here on.
    assert Path(done.session_dir) == _sessions(new_root) / receipt.commission_id
    # Its working directory went along with it: the task agent works on among what it had got done, not in
    # an empty directory made anew where the folder used to be.
    assert Path(done.workdir) == new_root / "nekopower" / "workspaces" / "_default" / "tasks" / workdir_name
    assert (Path(done.workdir) / "sorted so far.txt").read_text(encoding="utf-8") == "IMG_0001"
    assert not old_root.exists()


async def test_a_working_directory_goes_where_its_sessions_went_and_one_elsewhere_stays(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort", dispatch_text="sort the photos", source="dispatch", route="task_agent"
    )
    were = tmp_path / "where they were" / "sessions"
    recorded, current = were / commission.id, _sessions(tmp_path) / commission.id

    async def workdir(recorded_workdir: Path | None, kept_in: Path) -> Path:
        await host.ledger.update(
            commission.id, session_dir=str(recorded), workdir=str(recorded_workdir) if recorded_workdir else None
        )
        return host.task_agents._workdir_of(await host.ledger.get(commission.id), kept_in)

    # The session is where the ledger has it: so is the working directory, whichever it is.
    assert await workdir(recorded / "work", recorded) == recorded / "work"
    assert await workdir(tmp_path / "a project of the user", recorded) == tmp_path / "a project of the user"
    # The sessions are below the root of now. The ``work`` directory of its own session went along ...
    assert await workdir(recorded / "work", current) == current / "work"
    # ... and so did a directory inside the session of the commission that started this one ...
    assert await workdir(were / "its-parent" / "work" / "thumbnails", current) == (
        _sessions(tmp_path) / "its-parent" / "work" / "thumbnails"
    )
    # ... while a project of the user's is where it always was, and so is anything else outside the sessions.
    assert await workdir(tmp_path / "a project of the user", current) == tmp_path / "a project of the user"
    assert await workdir(were.parent / "beside the sessions", current) == were.parent / "beside the sessions"
    # None on record: the default one below the root of now.
    assert await workdir(None, current) == current / "work"

    # A commission from before the place of its session was recorded is told by its working directory.
    await host.ledger.update(commission.id, session_dir=None, workdir=str(recorded / "work"))
    older = await host.ledger.get(commission.id)
    assert host.task_agents._workdir_of(older, current) == current / "work"
    assert host.task_agents._workdir_of(older, recorded) == recorded / "work"


async def test_the_place_on_record_gives_way_only_to_a_session_that_has_something_in_it(hosts, tmp_path):
    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort", dispatch_text="sort the photos", source="dispatch", route="task_agent"
    )
    recorded, current = tmp_path / "where it was" / commission.id, _sessions(tmp_path) / commission.id
    await host.ledger.update(commission.id, session_dir=str(recorded))
    kept = await host.ledger.get(commission.id)

    def where() -> Path:
        return host.task_agents._session_dir_of(kept)

    # Nothing was said in either place: the one on record (the storage location was moved before the
    # commission got as far as a first word, or the place is simply new).
    assert where() == recorded
    current.mkdir(parents=True)
    assert where() == recorded
    # A record with nothing in it is not one.
    (current / "transcript.jsonl").write_bytes(b"")
    assert where() == recorded
    # Something was said below the root of now and nothing where the record points: the folder was moved.
    (current / "transcript.jsonl").write_text('{"type": "session"}\n', encoding="utf-8")
    assert where() == current
    recorded.mkdir(parents=True)
    (recorded / "transcript.jsonl").write_bytes(b"")
    assert where() == current
    # Something was said in both: the one on record, as the ledger was told.
    (recorded / "transcript.jsonl").write_text('{"type": "session"}\n', encoding="utf-8")
    assert where() == recorded

    # The same for a commission from before the place was recorded, found by its working directory.
    await host.ledger.update(commission.id, session_dir=None, workdir=str(recorded / "work"))
    older = await host.ledger.get(commission.id)
    assert older.session_dir is None and host.task_agents._session_dir_of(older) == recorded
    (recorded / "transcript.jsonl").unlink()
    assert host.task_agents._session_dir_of(older) == current


async def test_a_session_whose_transcript_was_cleaned_is_found_where_its_files_are(hosts, tmp_path):
    import shutil

    host = _host(hosts, tmp_path, ScriptedLLM([_report("ready", "done")]))
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="sort", dispatch_text="sort the photos", source="dispatch", route="task_agent"
    )
    # The data folder was moved by hand: the session came along, and the place on record is gone.
    recorded, current = tmp_path / "where it was" / commission.id, _sessions(tmp_path) / commission.id
    await host.ledger.update(commission.id, session_dir=str(recorded), workdir=str(recorded / "work"))
    kept = await host.ledger.get(commission.id)
    (current / "work").mkdir(parents=True)
    (current / "work" / "result.txt").write_text("the user's file", encoding="utf-8")
    (current / "transcript.jsonl").write_text('{"type": "session"}\n', encoding="utf-8")
    assert host.task_agents._session_dir_of(kept) == current

    # Old by now: what was said in it is removed, as the keeper of the space does.
    (current / "transcript.jsonl").unlink()

    # Taken up again, it goes on where its files are, not in a new, empty directory at the old place.
    assert host.task_agents._session_dir_of(kept) == current
    assert host.task_agents._workdir_of(kept, current) == current / "work"
    # With nothing left but an empty directory there is nothing to tell by: the place on record.
    shutil.rmtree(current / "work")
    assert host.task_agents._session_dir_of(kept) == recorded
    # And a place on record that is there is the place, whatever is below the root of now.
    (current / "work").mkdir()
    recorded.mkdir(parents=True)
    assert host.task_agents._session_dir_of(kept) == recorded


def test_the_host_and_the_runtime_call_the_transcript_by_the_same_name():
    from nekopower.host.paths import TRANSCRIPT_NAME
    from nekopower.runtime.session import TRANSCRIPT_FILE

    assert TRANSCRIPT_NAME == TRANSCRIPT_FILE


@pytest.mark.parametrize(("choice", "expected"), [("session", 1), ("once", 3)])
async def test_outside_reads_and_their_model_results_share_one_user_answer(hosts, tmp_path, choice, expected):
    from nekopower.host import call_audit
    from nekopower.host.reports import render_question

    document = tmp_path / "meeting.txt"
    document.write_text("fixture meeting minutes", encoding="utf-8")
    reads = [[call("read", {"file_path": str(document)}, f"read-{i}"), finish("tool_calls")]
             for i in range(3)]
    llm = ScriptedLLM([*reads, _report("ready", "summarized")])
    host = _host(hosts, tmp_path, llm)
    questions = []

    async def answer(_commission, ask):
        questions.append(ask)
        return choice

    host.permissions.set_asker(answer)
    receipt = await _dispatch(host, "Summarize the meeting minutes")
    await wait_status(host, receipt.commission_id, "done")
    assert len(questions) == expected
    for ask in questions:
        assert ask.category == "outside_read"
        assert ask.detail["path"] == str(document)
        displayed = render_question("Summarize the meeting minutes", ask.to_json(), "en")
        assert str(document) in displayed and ask.detail["content_to"] in displayed
        assert "deliver content to the model" in displayed
    assert len(llm.requests) == 4
    for i, messages in enumerate(llm.requests[1:]):
        assert any(m.get("tool_call_id") == f"read-{i}" and "fixture meeting minutes" in str(m["content"])
                   for m in messages)
    rows = await host.ledger.run(lambda db: call_audit.read_trace(db, receipt.commission_id, now=host.ledger._clock()))
    operations = [r for r in rows if r["target"] == "read"]
    transfers = [r for r in rows if r["kind"] == "transfer_content"]
    assert len(operations) == len(transfers) == 3
    assert {r["call_id"] for r in operations} == {r["parent_call_id"] for r in transfers}
    assert all(r["status"] == "completed" and r["target"].startswith("model:") for r in transfers)
    assert "meeting.txt" not in str(rows) and "fixture meeting minutes" not in str(rows)


async def test_keep_long_results_for_original_reader_and_require_grep(hosts, tmp_path):
    import re

    from nekopower.runtime.tools.fs import READ_MAX_BYTES

    document = tmp_path / "minutes.txt"
    document.write_text(("hit\n" * 251) + "hit " + ("账" * READ_MAX_BYTES) + " hit final-decision\n",
                        encoding="utf-8")
    llm = ScriptedLLM()
    host = _host(hosts, tmp_path, llm)
    questions = []

    async def answer(_commission, question):
        questions.append(question)
        return "session"

    host.permissions.set_asker(answer)
    llm.add(call("read", {"file_path": str(document)}, "long-original"), finish("tool_calls"))
    llm.add(call("grep", {"path": str(document), "pattern": "hit"}, "all-hits"), finish("tool_calls"))
    saved = []

    def read_retained():
        text = next(m["content"] for m in llm.last_request() if m.get("tool_call_id") == "all-hits")
        path = re.search(r"Full grep result stored at: (.+?\.txt)\.", text).group(1)
        saved.append(path)
        return [call("read", {"file_path": path}, "long-copy"), finish("tool_calls")]

    def search_retained():
        return [call("grep", {"path": saved[0], "pattern": "final-decision"}, "filtered"), finish("tool_calls")]

    async def revoke():
        await host.permission_store.set_mode("outside_read", "deny")

    llm.turns.extend([read_retained, search_retained, lambda: [
        revoke, call("grep", {"path": saved[0], "pattern": "final-decision"}, "revoked"), finish("tool_calls")],
        _report("ready", "done")])
    receipt = await _dispatch(host, "Find the final decision")
    await wait_status(host, receipt.commission_id, "done")
    results = {m["tool_call_id"]: m["content"] for batch in llm.requests for m in batch if m.get("tool_call_id")}
    assert saved and not Path(saved[0]).exists()
    assert len(questions) == 1
    assert "Use grep" in results["long-original"] and "Use grep" in results["long-copy"]
    assert "hit final-decision" in results["filtered"] and "final-decision" not in results["revoked"]
    assert all(len(results[key].encode("utf-8")) <= READ_MAX_BYTES
               for key in ("long-original", "all-hits", "long-copy", "filtered", "revoked"))


@pytest.mark.parametrize(("mode", "expected"), [("allow", 0), ("always_ask", 3)])
async def test_fetch_uses_other_tool_policy_once_per_action(hosts, tmp_path, monkeypatch, mode, expected):
    from nekopower.runtime.tools import web

    fetched = []
    questions = []

    async def fixture_page(url):
        fetched.append(url)
        return "synthetic page"

    async def answer(_commission, question):
        questions.append(question.category)
        return "once"

    monkeypatch.setattr(web, "web_fetch", fixture_page)
    url = "https://example.invalid/fixture"
    reads = [[call("web_fetch", {"url": url}, f"fetch-{i}"), finish("tool_calls")] for i in range(3)]
    host = _host(hosts, tmp_path, ScriptedLLM([*reads, _report("ready", "done")]))
    host.permissions.set_asker(answer)
    await host.permission_store.set_mode("other", mode)
    receipt = await _dispatch(host, "Fetch the example page")
    await wait_status(host, receipt.commission_id, "done")
    assert fetched == [url, url, url]
    assert questions == ["other"] * expected


@pytest.mark.parametrize("tighten_at_delivery", [False, True])
async def test_space_read_uses_workdir_rule_at_delivery(hosts, tmp_path, monkeypatch, tighten_at_delivery):
    path = tmp_path / "shared-knowledge.txt"
    path.write_text("knowledge fixture", encoding="utf-8")
    llm = ScriptedLLM([[call("read", {"file_path": str(path)}, "space-file"), finish("tool_calls")],
                       _report("ready", "done")])
    host = _host(hosts, tmp_path, llm)
    await host.permission_store.set_mode("outside_read", "deny")

    async def contains(candidate):
        return Path(candidate) == path

    manager = host.task_agents
    monkeypatch.setattr(manager._space, "contains", contains)
    original = manager._cb_execution_action
    async def check(session, payload):
        if tighten_at_delivery and payload.get("phase") == "finish":
            await host.permission_store.set_mode("workdir_files", "deny")
        return await original(session, payload)

    monkeypatch.setattr(manager, "_cb_execution_action", check)
    receipt = await _dispatch(host, "Read the shared knowledge")
    await wait_status(host, receipt.commission_id, "done")
    result = next(m["content"] for m in llm.requests[1] if m.get("tool_call_id") == "space-file")
    assert ("knowledge fixture" in result) == (not tighten_at_delivery)


@pytest.mark.parametrize("interruption", ["none", "before_finish", "during_finish"])
async def test_job_source_requires_a_completed_command(hosts, tmp_path, monkeypatch, interruption):
    import os
    tool, command = ("pwsh", "Write-Output held-job") if os.name == "nt" else ("bash", "echo held-job")
    llm = ScriptedLLM([[call(tool, {"command": command, "description": "fixture", "run_in_background": True}, "start"),
                        finish("tool_calls")],
                       [call("job_list", {}, "list"), finish("tool_calls")],
                       [call("job_output", {"job_id": "job-1", "wait": True}, "output"), finish("tool_calls")],
                       _report("ready", "done")])
    host = _host(hosts, tmp_path, llm)
    await host.permission_store.set_mode("run_command", "allow")
    audit = host.task_agents._execution_audit
    original = audit.begin
    delivering = asyncio.Event()
    async def begin(commission, session, kind, target, permit, deliver, live):
        async def refuse(record):
            delivering.set()
            if interruption == "during_finish":
                await asyncio.Event().wait()
            return False
        return await original(commission, session, kind, target, permit, refuse if target == tool else deliver, live)
    monkeypatch.setattr(audit, "begin", begin)
    manager = host.task_agents
    original_action = manager._cb_execution_action
    async def action(session, payload):
        if payload.get("phase") == "job_notice":
            return {"allow": False}
        if payload.get("phase") == "finish" and payload.get("started_job"):
            if interruption == "before_finish":
                await manager._run_over(manager._held_by[session])
            elif interruption == "during_finish":
                finishing = asyncio.create_task(original_action(session, payload))
                try:
                    await asyncio.wait_for(delivering.wait(), 3)
                finally:
                    finishing.cancel()
                    await asyncio.gather(finishing, return_exceptions=True)
                assert finishing.cancelled()
                await manager._run_over(manager._held_by[session])
                return {"allow": False}
        return await original_action(session, payload)
    monkeypatch.setattr(manager, "_cb_execution_action", action)
    receipt = await _dispatch(host, "Collect the example job")
    await wait_status(host, receipt.commission_id, "done")
    replies = {m["tool_call_id"]: m["content"] for batch in llm.requests for m in batch if m.get("tool_call_id")}
    assert "could not be delivered" in replies["start"]
    assert ("job-1" in replies["list"]) == (interruption == "none")
    assert ("held-job" in replies["output"]) == (interruption == "none")


async def test_path_resolution_precedes_the_rule_used_for_approval(hosts, tmp_path, monkeypatch):
    document = tmp_path / "example.txt"
    document.write_text("expected fixture text", encoding="utf-8")
    llm = ScriptedLLM([[call("read", {"file_path": str(document)}, "read"), finish("tool_calls")],
                       _report("ready", "done")])
    host = _host(hosts, tmp_path, llm)
    manager = host.task_agents
    inspect_path = manager._rule_on_other_session

    async def resolve(*args, **kwargs):
        await host.permission_store.set_mode("outside_read", "always_ask")
        return await inspect_path(*args, **kwargs)

    asked = []
    async def approve(_, question):
        asked.append(question)
        return "once"

    monkeypatch.setattr(manager, "_rule_on_other_session", resolve)
    host.permissions.set_asker(approve)
    receipt = await _dispatch(host, "Read the fixture")
    await wait_status(host, receipt.commission_id, "done")
    assert len(asked) == 1 and asked[0].category == "outside_read"
    assert any(m.get("tool_call_id") == "read" and "expected fixture text" in m["content"] for m in llm.requests[1])
