"""The host's side of the limits of a commission in a runtime that does not report its tokens (``_cb_budget_work``).

The runtime measures how long the commission works and how many messages it
is sent (``nekopower/acp/limits.py``) and asks the host's ``budget`` with a
``work`` payload when either reaches the limit. The user is asked as for
tokens, by a question of its own; refused, the task agent is told to hand
over in one more turn, and asked again after that the commission is stuck.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config.prompts import prompts_nekopower_brain as brain_texts
from nekopower.host.conversation import RecentConversation
from nekopower.host.journal import listing
from nekopower.host.ledger import SESSION_ROWS_PREFIX
from nekopower.host.task_agents.types import _WORK_REASON
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    outbox,
    scripted_runtime,
    untold,
    wait_status,
    wait_until,
)


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


def _host(hosts: list[Any], tmp_path: Path, llm: Any) -> Any:
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: llm), task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(), conversation=RecentConversation(),
    )
    hosts.append(host)
    return host


async def _at_work(hosts: list[Any], tmp_path: Path) -> tuple[Any, str, str, asyncio.Event]:
    """A commission at work, held in its first model request until the returned event is set."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        entered.set()
        await release.wait()

    llm = ScriptedLLM([[hold, call("report", {"status": "ready", "summary": "done"}, "call-r"), finish("tool_calls")]])
    host = _host(hosts, tmp_path, llm)
    commission_id = (await host.dispatch("tidy the folder", lanlan_name="Lan", lang="en")).commission_id
    await asyncio.wait_for(entered.wait(), 20)
    session_id = host.task_agents._sessions[commission_id].session_id
    return host, commission_id, session_id, release


async def test_reaching_a_limit_of_work_asks_the_user_and_an_allowance_lets_it_go_on(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    asking = asyncio.ensure_future(
        host.task_agents._cb_budget(session_id, {"work": {"measure": "time", "used": 4 * 3600.0, "more": 4 * 3600.0}})
    )
    waiting = await wait_status(host, commission_id, "waiting_user")
    question = waiting.question()
    assert question["category"] == "work_time_limit" and question["detail"] == {"used": "4", "more": "4"}
    assert await host.answer(commission_id, "yes", choice="once")
    assert await asyncio.wait_for(asking, 20) == {"allow": True}
    # Opened again (in a session begun anew, say): nothing was refused of it.
    assert await host.task_agents._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True}
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


async def test_refused_it_hands_over_in_one_turn_and_is_stuck_after_that(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    work = {"work": {"measure": "messages", "used": 60, "more": 60}}
    asking = asyncio.ensure_future(host.task_agents._cb_budget(session_id, work))
    question = (await wait_status(host, commission_id, "waiting_user")).question()
    assert question["category"] == "work_message_limit" and question["detail"] == {"used": "60", "more": "60"}
    assert await host.answer(commission_id, "no", choice="deny")
    assert await asyncio.wait_for(asking, 20) == {"notice": brain_texts.TASK_AGENT_WORK_WIND_UP}
    kept = await host.ledger.get(commission_id)
    # On record for this commission alone: the work it is part of is not refused more tokens by it.
    assert kept.usage_refused == 0 and kept.wind_up_left == 0
    assert commission_id in host.task_agents._refused_work and commission_id not in host.task_agents._refused_more
    # Opened again in a session begun anew: what the user said holds, and it is stuck, not given more.
    assert await host.task_agents._cb_budget(session_id, {"work": {"standing": True}}) == {"stop": True}
    blocked = await wait_status(host, commission_id, "blocked")
    assert blocked.status_reason == _WORK_REASON and "time or of messages" in blocked.result_summary
    release.set()
    await let_go(host)


def test_a_commission_goes_on_from_what_it_took_and_up_to_where_the_user_let_it(monkeypatch) -> None:
    from config import nekopower_settings
    from nekopower.acp.limits import WorkMeter

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 100)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 10)
    meter = WorkMeter.from_settings()
    assert meter.told(0.0) == {"seconds": 0.0, "messages": 0}
    meter.seconds, meter.messages = 100.0, 4
    assert meter.over(0.0, sending=True) == "time"
    # Allowed as much again, from what was used by then; what it is given to hand over in is no word of the user's.
    meter.allow_more("time", 0.0)
    meter.allow_more("messages", 0.0, 1)
    told = meter.told(0.0)
    assert told == {"seconds": 100.0, "messages": 4, "seconds_allowed": 200.0} and meter.messages_allowed == 5
    again = WorkMeter.from_settings(None, told)
    assert (again.seconds, again.messages, again.seconds_allowed, again.messages_allowed) == (100.0, 4, 200.0, 10)
    assert again.told(0.0) == told and again.over(0.0, sending=True) is None
    # What the user set since holds, where it is more; a limit they took away is none, whatever was allowed before.
    assert WorkMeter.from_settings({"seconds": 500}, told).seconds_allowed == 500.0
    assert WorkMeter.from_settings({"seconds": 50}, told).seconds_allowed == 200.0
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    unlimited = WorkMeter.from_settings(None, told)
    # What they allowed before is not forgotten by it, for when there is a limit again.
    assert not unlimited.limits_time and unlimited.told(0.0) == told
    # Nothing readable is nothing taken.
    for unread in (None, {}, {"text": "?"}, {"seconds": "4", "messages": True}, {"seconds": float("nan"), "messages": -3}):
        assert WorkMeter.from_settings(None, unread).told(0.0) == {"seconds": 0.0, "messages": 0}


async def test_what_a_commission_took_is_handed_back_with_it_and_to_no_other(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    manager = host.task_agents
    for told in ({"seconds": 60.0, "messages": 3, "seconds_allowed": None}, {"seconds": 90.5, "messages": 4, "messages_allowed": 64}):
        manager._on_runtime_event({"type": "work", "session_id": session_id, "seq": 7, **told})
    took = {"seconds": 90.5, "messages": 4, "messages_allowed": 64}
    # Its latest word, handled before the answer, and as it was told.
    assert await manager._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True, "took": took}
    assert await host.ledger.last_event_of("another", "work") is None
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


@pytest.mark.parametrize(("kind", "first", "then"), [
    ("work", {"seconds": 60.0, "messages": 3}, {"seconds": 90.0, "messages": 9}),
    ("context", {"used": 3000, "window": 200_000}, {"used": 9000, "window": 200_000}),
], ids=["work", "context"])
async def test_what_a_runtime_tells_of_itself_is_put_down_once_the_ledger_takes_it(
    hosts, tmp_path, monkeypatch, kind: str, first: dict[str, Any], then: dict[str, Any],
) -> None:
    """The session may be over with it, or it stays as it is: no later word makes up for one that is lost. Of two that wait the last holds."""
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr(nekopower_settings, "OUTBOX_RETRY_MAX_SECONDS", 0.02)
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    append, locked = host.ledger.append_event, [True]

    async def writing(of: str, row: str, payload: Any = None) -> int:
        if row == kind and locked:
            raise RuntimeError("database is locked")
        return await append(of, row, payload)

    async def takes_anything() -> bool:
        return not locked

    monkeypatch.setattr(host.ledger, "append_event", writing)
    monkeypatch.setattr(host.ledger, "takes_writes", takes_anything)
    host.task_agents._on_runtime_event({"type": kind, "session_id": session_id, "seq": 7, **first})
    host.task_agents._on_runtime_event({"type": kind, "session_id": session_id, "seq": 8, **then})
    # The commission goes on, and is over before it can be written.
    release.set()
    await wait_status(host, commission_id, "done")
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    of = commission_id if kind == "work" else f"{SESSION_ROWS_PREFIX}{session_id}"
    assert await host.ledger.last_event_of(of, kind) is None
    locked.clear()
    await wait_until(lambda: not host.task_agents._rows_owed, what="that being put down")
    assert await host.ledger.last_event_of(of, kind) == then and await _rows_written(host, of, kind) == 1
    await let_go(host)


async def test_a_commission_goes_on_from_what_it_took_though_that_is_not_on_record_yet(hosts, tmp_path, monkeypatch) -> None:
    """Given an older count, it would be given more than the user allows; and with none at all it would not go on."""
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "OUTBOX_RETRY_BASE_SECONDS", 0.01)
    monkeypatch.setattr(nekopower_settings, "OUTBOX_RETRY_MAX_SECONDS", 0.02)
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    manager, append, locked = host.task_agents, host.ledger.append_event, []

    async def writing(of: str, row: str, payload: Any = None) -> int:
        if row == "work" and locked:
            raise RuntimeError("database is locked")
        return await append(of, row, payload)

    async def takes_anything() -> bool:
        return not locked

    monkeypatch.setattr(host.ledger, "append_event", writing)
    monkeypatch.setattr(host.ledger, "takes_writes", takes_anything)
    first, then = {"seconds": 60.0, "messages": 3}, {"seconds": 90.0, "messages": 9}
    manager._on_runtime_event({"type": "work", "session_id": session_id, "seq": 7, **first})
    assert await manager._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True, "took": first}
    locked.append(True)
    manager._on_runtime_event({"type": "work", "session_id": session_id, "seq": 8, **then})
    assert await manager._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True, "took": then}
    assert await host.ledger.last_event_of(commission_id, "work") == first
    locked.clear()
    await wait_until(lambda: not manager._rows_owed, what="that being put down")
    assert await manager._cb_budget(session_id, {"work": {"standing": True}}) == {"allow": True, "took": then}
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


async def test_how_full_the_context_is_cuts_nothing_the_agent_says_and_begins_no_turn(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    manager = host.task_agents
    session = manager._sessions[commission_id]
    session.text[:] = ["half a sen"]
    begun = session.turn_id
    before = (await listing.rows(host, [session_id]))[session_id]["rev"]
    manager._on_runtime_event({"type": "context", "session_id": session_id, "seq": 7, "used": 12_797, "window": 258_400})
    await manager.settle()
    # Of the session, and not of what it is at.
    assert await host.ledger.last_event_of(f"{SESSION_ROWS_PREFIX}{session_id}", "context") == {"used": 12_797, "window": 258_400}
    assert await host.ledger.last_event_of(commission_id, "context") is None
    # Its row in the list is newer by it: that is what a page asks for the number anew by.
    assert (await listing.rows(host, [session_id]))[session_id]["rev"] > before
    assert session.text == ["half a sen"] and session.turn_id == begun
    # No request of a model, and none of the length of a conversation the host itself sums up.
    kept = await host.ledger.get_session(session_id)
    assert (kept.requests, kept.context_tokens, (await host.ledger.get(commission_id)).requests) == (0, 0, 0)
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


def test_the_question_and_the_notice_are_written_in_every_language() -> None:
    for texts in brain_texts.PERMISSION_CATEGORY_TEXTS.values():
        for category in ("work_time_limit", "work_message_limit"):
            assert "{used}" in texts[category] and "{more}" in texts[category]
            assert texts[category].format(used="4", more="4")
    assert set(brain_texts.WORK_LIMIT_STOPPED_TEXT) == set(brain_texts.USAGE_LIMIT_STOPPED_TEXT)


async def test_an_agent_that_goes_while_the_user_is_asked_for_more_leaves_no_question_behind(hosts, tmp_path, monkeypatch) -> None:
    """The question the host asks the user at a limit is taken off the commission when the agent's process goes.

    The run ends in an error and the commission with it: no card is left that
    an answer would do nothing for. (What is not so: the host's own wait for
    that answer, ``_ask`` on ``session.question``, is not ended with the
    session; it goes on until the host shuts down. That is the host's path
    for any runtime that ends while it asks, and is left to it.)
    """
    import os
    import sys

    from config import nekopower_settings
    from nekopower import runtime_drivers
    from nekopower.acp.catalog import Detect, Kind
    from nekopower.acp.driver import AcpLaunch
    from nekopower.acp.provider import AcpKindDriver

    fake = Path(__file__).with_name("fake_acp.py")
    home = tmp_path / "agent-home"

    class FakeKind(AcpKindDriver):
        """A kind of the catalog whose program is the fake agent."""

        def installed(self) -> bool:
            return True

        def launch(self) -> Any:
            # Its answer takes longer than the time the commission may work.
            return AcpLaunch(argv=(sys.executable, str(fake)), env={"FAKE_ACP_HOME": str(home), "FAKE_ACP_ECHO_SECONDS": "30"})

    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none")
    driver = FakeKind(kind, environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), driver))
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    waiting = await wait_status(host, commission_id, "waiting_user", timeout=30)
    assert waiting.question()["category"] == "work_time_limit"
    # The user has not answered when the agent's process goes.
    runtime = host.task_agents.runtime_instance("fake")
    session_id = host.task_agents._sessions[commission_id].session_id
    runtime._sessions[session_id].process.connection.kill()

    async def moved_on() -> bool:
        commission = await host.ledger.get(commission_id)
        return commission is not None and commission.status != "waiting_user"

    await wait_until(moved_on, timeout=20, what="the commission leaving its question")
    kept = await host.ledger.get(commission_id)
    # Not left at a question nobody can answer usefully: it failed with its run.
    assert (kept.status, kept.question()) == ("failed", None)
    assert kept.status_reason == "the runtime process exited"
    await let_go(host)


def _fake_kind(tmp_path: Path, monkeypatch: Any, *, says_retrying: tuple[str, ...] = (), **env: str) -> Path:
    """A kind of the catalog whose program is the fake agent, its sessions taken up again; returns where it records."""
    import os
    import sys

    from nekopower import runtime_drivers
    from nekopower.acp.catalog import Detect, Kind
    from nekopower.acp.driver import AcpLaunch
    from nekopower.acp.provider import AcpKindDriver

    fake = Path(__file__).with_name("fake_acp.py")
    home = tmp_path / "agent-home"

    class FakeKind(AcpKindDriver):
        def installed(self) -> bool:
            return True

        def launch(self) -> Any:
            return AcpLaunch(argv=(sys.executable, str(fake)), env={"FAKE_ACP_HOME": str(home), **env})

    kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none", resume=True, says_retrying=says_retrying)
    driver = FakeKind(kind, environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), driver))
    return home


def _failures(manager: Any, monkeypatch: Any) -> list[str]:
    """What each failure of a commission is told as (``said``), as the host puts it down."""
    told: list[str] = []
    fail = manager._fail

    async def noted(commission_id: str, reason: str, **how: Any) -> Any:
        told.append(how["said"])
        return await fail(commission_id, reason, **how)

    monkeypatch.setattr(manager, "_fail", noted)
    return told


def _ends_seen(manager: Any, monkeypatch: Any, *, without_inputs: bool = False) -> list[tuple[Any, int]]:
    """Each error end of a run as the host gets it: the inputs it says were taken, and how many were sent.

    ``without_inputs``: the end does not say (as a runtime may not), the host is given it so.
    """
    seen: list[tuple[Any, int]] = []
    handle = type(manager)._handle

    async def watched(self: Any, event: dict[str, Any]) -> Any:
        if event.get("type") == "ended" and event.get("reason") == "error":
            if without_inputs:
                event = {key: value for key, value in event.items() if key != "inputs"}
            session = self._sessions.get(self._held_by.get(event.get("session_id"), ""))
            seen.append((event.get("inputs"), session.sent if session is not None else -1))
        return await handle(self, event)

    monkeypatch.setattr(type(manager), "_handle", watched)
    return seen


def _prompts(home: Path) -> list[str]:
    record = home / "fake-record.jsonl"
    if not record.exists():
        return []
    return [entry["text"] for entry in map(json.loads, record.read_text(encoding="utf-8").splitlines()) if entry["kind"] == "session/prompt"]


async def _rows_written(host: Any, commission_id: str, kind: str) -> int:
    return await host.ledger.run(
        lambda conn: conn.execute("SELECT COUNT(*) FROM events WHERE commission_id = ? AND type = ?", (commission_id, kind)).fetchone()[0]
    )


async def test_a_page_is_told_that_the_agent_tries_again_and_nobody_else(hosts, tmp_path, monkeypatch) -> None:
    """As Codex offline: tries of its own from the first request on, for minutes; then it fails."""
    go_on = tmp_path / "go-on"
    home = _fake_kind(
        tmp_path, monkeypatch, says_retrying=("codex", "error", "willRetry"),
        FAKE_ACP_STEPS=json.dumps(["offline 4", "say another way", "offline 5", f"until {go_on}", "fail offline"]),
    )
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.set_default_runtime("fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id

    async def tries_again_twice() -> bool:
        return await _rows_written(host, commission_id, "retrying") == 2

    await wait_until(tries_again_twice, timeout=20, what="the agent trying again after it said something")
    await host.task_agents.settle()
    session_id = host.task_agents._sessions[commission_id].session_id
    page = await host.journal.page(session_id, before=None, limit=80)
    # The turn began with it, with what the agent was given; the last of it is how it stands now.
    assert [entry["type"] for entry in page["entries"]] == ["turn", "brief", "retrying", "reply", "retrying"]
    assert page["entries"][0]["end"] is None
    # Nine tries, two rows. None of them is among what a model may be given of the commission.
    assert "retrying" not in {event.type for event in await host.ledger.events(commission_id)}
    assert (await host.ledger.get(commission_id)).status == "working"
    go_on.touch()
    await wait_status(host, commission_id, "failed", timeout=30)
    await let_go(host)
    after = await host.journal.page(session_id, before=None, limit=80)
    assert [entry["end"] for entry in after["entries"] if entry["type"] == "turn"] == ["failed"]
    assert await _rows_written(host, commission_id, "turn_start") == 1 and len(_prompts(home)) == 1


async def test_a_commission_whose_agent_only_tried_again_is_given_in_full_when_taken_up_again(hosts, tmp_path, monkeypatch) -> None:
    """That it cannot reach its service is no sign that it has what it was sent."""
    home = _fake_kind(
        tmp_path, monkeypatch, says_retrying=("codex", "error", "willRetry"), FAKE_ACP_STEPS=json.dumps(["offline 3", "fail offline"]),
    )
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.set_default_runtime("fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "failed", timeout=30)
    await let_go(host)
    assert await host.tell(commission_id, "go on")

    async def sent_again() -> bool:
        return len(_prompts(home)) == 2

    await wait_until(sent_again, timeout=30, what="the commission being sent again")
    assert all("fix the header of the shop site" in text for text in _prompts(home))
    await wait_status(host, commission_id, "failed", timeout=30)
    await let_go(host)


async def test_what_was_begun_before_the_agent_tries_again_is_over_with_it(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    manager = host.task_agents
    for seq, event in enumerate((
        {"type": "thinking", "delta": "hm"}, {"type": "retrying"}, {"type": "thinking", "delta": "so"}, {"type": "retrying"},
        {"type": "text", "delta": "Half a sen"}, {"type": "retrying"}, {"type": "text", "delta": "A whole one."},
    )):
        manager._on_runtime_event({**event, "session_id": session_id, "seq": 100 + seq})
    await manager.settle()
    page = await host.journal.page(session_id, before=None, limit=80)
    # Whatever it does next stands after it: that is how a page knows that it got through.
    assert [entry["type"] for entry in page["entries"]] == [
        "turn", "brief", "thinking", "retrying", "thinking", "retrying", "reply", "retrying", "reply",
    ]
    assert [entry["text"] for entry in page["entries"] if entry["type"] in ("thinking", "reply")][:3] == ["hm", "so", "Half a sen"]
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


async def test_a_commission_the_agent_was_never_given_is_given_in_full_when_taken_up_again(hosts, tmp_path, monkeypatch) -> None:
    """The host could not say whether a commission may be worked on, so its opening was never sent: it is not on record as opened.

    The run ends in an error before the agent is sent anything. Taken up
    again, the agent is told what the commission is, and not only what the
    user said since.
    """
    home = _fake_kind(tmp_path, monkeypatch)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    first = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, first, "done", timeout=30)).runtime == "fake"
    await wait_until(lambda: not host.task_agents.running, what="the session being released")

    manager = host.task_agents
    asks = manager._cb_budget_work
    failed: list[str] = []

    async def locked_once(session_id: str, work: dict[str, Any]) -> Any:
        if work.get("standing") and not failed:
            failed.append(session_id)
            raise RuntimeError("the ledger is locked")
        return await asks(session_id, work)

    monkeypatch.setattr(manager, "_cb_budget_work", locked_once)
    said = _failures(manager, monkeypatch)
    told = len(_prompts(home))
    second = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, second, "failed", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert failed and len(_prompts(home)) == told and (await host.ledger.get(second)).runtime == "fake"
    events = [event.type for event in await host.ledger.events(second)]
    # Not opened: it could not start, rather than stopped.
    assert ("opened" not in events, said) == (True, ["start"]), events

    assert await host.tell(second, "please try again")
    await wait_status(host, second, "done", timeout=30)
    given = _prompts(home)[told:]
    assert len(given) == 1 and "fix the header of the shop site" in given[0] and "please try again" in given[0], given
    await let_go(host)


async def test_after_a_first_commission_stopped_before_a_sign_of_the_agent_the_next_is_told_what_heads_a_session(
    hosts, tmp_path, monkeypatch,
) -> None:
    """The agent may never have had it: who it is, what holds for it and how the host's tools are used."""
    let_it = tmp_path / "let-it"
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(let_it))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    first = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    await host.abort(first)
    stopped = await wait_status(host, first, "cancelled", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    let_it.touch()
    second = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, second, "done", timeout=30)).session_id == stopped.session_id
    third = (await host.dispatch("fix the menu of the shop site", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, third, "done", timeout=30)).session_id == stopped.session_id
    head = "[From the host, for this commission]"
    assert [text.startswith(head) for text in _prompts(home)] == [True, True, False]
    assert "fix the footer of the shop site" in _prompts(home)[1]
    await let_go(host)


async def test_a_session_whose_note_cannot_be_read_now_stays_with_its_agent(hosts, tmp_path, monkeypatch) -> None:
    """The commission fails with the reason; the built-in runtime does not take the session over, and the next one goes on in it."""
    from nekopower.acp import driver as acp_driver

    home = _fake_kind(tmp_path, monkeypatch)
    # (What the built-in runtime would answer, were it given the commission.)
    host = _host(hosts, tmp_path, ScriptedLLM([[call("report", {"status": "ready", "summary": "done"}, "call-r"), finish("tool_calls")]]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    first = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    session_id = (await wait_status(host, first, "done", timeout=30)).session_id
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    said = _failures(host.task_agents, monkeypatch)
    read, told = Path.read_text, len(_prompts(home))

    def in_use(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name == acp_driver.NOTE_FILE:
            raise PermissionError(13, "in use by another program")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(acp_driver, "_NOTE_PAUSES", (0.01, 0.01))
        patched.setattr(Path, "read_text", in_use)
        second = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
        over = await wait_status(host, second, "failed", "blocked", "done", timeout=30)
        await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert (over.status, over.runtime, over.session_id, said) == ("failed", "fake", session_id, ["start"])
    assert "could not be read" in over.status_reason and len(_prompts(home)) == told
    assert "runtime_fallback" not in [event.type for event in await host.ledger.events(second)]
    assert (await host.ledger.get_session(session_id)).runtime == "fake"
    # It says nothing of the agent: other work goes to it as before.
    assert host.task_agents._runtimes.last_error_of("fake") is None

    assert await host.tell(second, "please try again")
    done = await wait_status(host, second, "done", timeout=30)
    assert (done.runtime, done.session_id) == ("fake", session_id)
    given = _prompts(home)[told:]
    assert len(given) == 1 and "fix the header of the shop site" in given[0] and "please try again" in given[0], given
    # The agent's own session, taken up: a second one was never made.
    kinds = [json.loads(line)["kind"] for line in (home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kinds.count("session/new") == 1
    await let_go(host)


async def test_the_same_commission_without_word_of_what_its_run_took_is_put_down_as_before(hosts, tmp_path, monkeypatch) -> None:
    """Where the error that ends a run does not say how many texts it took, the host goes by what it sent, as before."""
    home = _fake_kind(tmp_path, monkeypatch)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    manager = host.task_agents
    asks = manager._cb_budget_work

    async def locked(session_id: str, work: dict[str, Any]) -> Any:
        if work.get("standing"):
            raise RuntimeError("the ledger is locked")
        return await asks(session_id, work)

    monkeypatch.setattr(manager, "_cb_budget_work", locked)
    said = _failures(manager, monkeypatch)
    ends = _ends_seen(manager, monkeypatch, without_inputs=True)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "failed", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert ends == [(None, 1)] and _prompts(home) == []
    events = [event.type for event in await host.ledger.events(commission_id)]
    assert ("opened" in events, said) == (True, ["run"]), events
    await let_go(host)


@pytest.mark.parametrize(("at_work", "late"), [(True, False), (True, True), (False, True)], ids=["waiting", "on-its-way", "not-yet-at-work"])
async def test_what_the_user_adds_and_a_run_that_fails_did_not_take_is_told_with_the_next(
    hosts, tmp_path, monkeypatch, at_work: bool, late: bool,
) -> None:
    """A run of the built-in runtime that took its opening fails with what the user said since not yet taken: it stopped.

    Its opening is on record as in the session, also where nothing yet
    showed it at work, and is not given again. What the user said since is:
    it waited in the session, or was still on its way there.
    """
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        entered.set()
        await release.wait()

    gone = RuntimeError("the model went away")
    llm = ScriptedLLM([[*([say("looking at the folder")] if at_work else []), hold, gone], *([[gone]] * 8)])
    host = _host(hosts, tmp_path, llm)
    manager = host.task_agents
    said = _failures(manager, monkeypatch)
    ends = _ends_seen(manager, monkeypatch)
    commission_id = (await host.dispatch("tidy the folder", lanlan_name="Lan", lang="en")).commission_id
    await asyncio.wait_for(entered.wait(), 20)
    # What the user says next waits in the session, or is on its way to it, as its run fails: not taken by it.
    runtime = manager.runtime_instance(manager._sessions[commission_id].runtime_name)
    on_its_way = asyncio.Event()
    for command in ("steer", "follow_up"):
        sends = getattr(runtime, command)

        async def slow(*args: Any, _sends: Any = sends, **more: Any) -> Any:
            on_its_way.set()
            if late:
                await wait_until(lambda: bool(ends), timeout=20, what="the run's end")
            return await _sends(*args, **more)

        monkeypatch.setattr(runtime, command, slow)
    telling = asyncio.ensure_future(host.tell(commission_id, "keep the photos"))
    await asyncio.wait_for(on_its_way.wait(), 20)
    if not late:
        assert await telling
    release.set()
    await wait_status(host, commission_id, "failed", timeout=30)
    await asyncio.gather(telling, return_exceptions=True)
    # Its opening taken, what came after it not (the run counts what it was given, taken or not).
    assert ends == [(1 if late else 2, 2)]
    events = [event.type for event in await host.ledger.events(commission_id)]
    assert ("opened" in events, said) == (True, ["run"]), events
    # (Come in after the run was over, it may be in the conversation by now, and is not told again then.)
    assert untold(manager, commission_id) == ["keep the photos"] or (late and untold(manager, commission_id) == [])
    await wait_until(lambda: not host.task_agents.running, what="the session being released")

    llm.turns.clear()
    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    asked = json.dumps(llm.requests[-1], default=str)
    # (And it may have got there as the session was being closed, with nobody left to hear of it.)
    times = asked.count("keep the photos")
    assert asked.count(f"Commission {commission_id}") == 1 and (1 <= times <= 2 if late else times == 1), asked
    assert asked.rindex("keep the photos") < asked.rindex("go on")
    await let_go(host)


async def test_what_the_user_said_to_a_commission_taken_up_again_is_kept_where_the_agent_was_never_given_it(hosts, tmp_path, monkeypatch) -> None:
    """A commission opened before is taken up again, and the host cannot say whether it may go on: what the user said is kept.

    The run ends before the agent is sent anything. The commission had
    started before, so it stopped rather than did not start; what the user
    said is told with what is said next, not lost.
    """
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_FAIL_FIRST="1")
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    # Opened, and its run fails at work (the agent took its opening).
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, commission_id, "failed", timeout=30)).runtime == "fake"
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert "opened" in [event.type for event in await host.ledger.events(commission_id)]

    manager = host.task_agents
    asks = manager._cb_budget_work
    failed: list[str] = []

    async def locked_once(session_id: str, work: dict[str, Any]) -> Any:
        if work.get("standing") and not failed:
            failed.append(session_id)
            raise RuntimeError("the ledger is locked")
        return await asks(session_id, work)

    monkeypatch.setattr(manager, "_cb_budget_work", locked_once)
    said = _failures(manager, monkeypatch)
    told = len(_prompts(home))
    assert await host.tell(commission_id, "keep the photos")
    await wait_status(host, commission_id, "failed", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert (failed != [], len(_prompts(home)), said) == (True, told, ["run"])

    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    given = _prompts(home)[told:]
    assert len(given) == 1 and "keep the photos" in given[0] and "go on" in given[0], given
    await let_go(host)


async def test_what_the_user_adds_while_the_host_cannot_say_whether_it_may_go_on_is_told_with_the_next(hosts, tmp_path, monkeypatch) -> None:
    """Said to the session while it waits for the host's word, and never sent on: told once it is taken up again, once."""
    home = _fake_kind(tmp_path, monkeypatch)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    manager = host.task_agents
    asks = manager._cb_budget_work
    asked, answer = asyncio.Event(), asyncio.Event()

    async def locked_once(session_id: str, work: dict[str, Any]) -> Any:
        if work.get("standing") and not asked.is_set():
            asked.set()
            await answer.wait()
            raise RuntimeError("the ledger is locked")
        return await asks(session_id, work)

    monkeypatch.setattr(manager, "_cb_budget_work", locked_once)
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await asyncio.wait_for(asked.wait(), 20)
    assert await host.tell(commission_id, "make it blue")
    assert await host.tell(commission_id, "keep the logo")
    answer.set()
    await wait_status(host, commission_id, "failed", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert _prompts(home) == []

    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    (given,) = _prompts(home)
    said = ["fix the footer of the shop site", "make it blue", "keep the logo", "go on"]
    # (The commission itself says what it is, and what the user said it with.)
    assert [given.count(text) for text in said] == [2, 1, 1, 1], given
    assert sorted(said, key=given.index) == said, given
    await let_go(host)


async def _failed_and_let_go(host: Any, commission_id: str) -> None:
    await wait_status(host, commission_id, "failed", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")


_SAYS_IT_FIRST = pytest.mark.parametrize("saying", [{}, {"FAKE_ACP_REFUSES_SAYING": "The service is busy."}], ids=["at-once", "says-so-first"])


@_SAYS_IT_FIRST
async def test_what_the_user_adds_and_the_agent_refuses_is_told_with_the_next(hosts, tmp_path, monkeypatch, saying: dict[str, str]) -> None:
    """The agent takes the commission, and answers what the user adds with an error: told once it is taken up again.

    With what was said after it, which the agent is not sent by itself: the host is closing the session.
    """
    let_it, refuse_it = tmp_path / "let-it", tmp_path / "refuse-it"
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(let_it), FAKE_ACP_REFUSES="make it blue", FAKE_ACP_REFUSES_ONCE_IN=str(refuse_it), **saying)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    assert await host.tell(commission_id, "make it blue")
    let_it.touch()
    await wait_until(lambda: len(_prompts(home)) == 2, what="the agent being sent what the user added")
    assert await host.tell(commission_id, "keep the logo")
    refuse_it.touch()
    await _failed_and_let_go(host, commission_id)
    assert len(_prompts(home)) == 2

    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    assert _prompts(home)[2:] == ["make it blue\n\nkeep the logo\n\ngo on"]
    await let_go(host)


@_SAYS_IT_FIRST
async def test_a_commission_the_agent_refuses_is_given_in_full_when_taken_up_again(hosts, tmp_path, monkeypatch, saying: dict[str, str]) -> None:
    """Refused with nothing done, twice: what the user said since is not lost.

    Nor is what the commission is, with no sign of the agent. (Where it
    said something it counts as opened: it is in the agent's own session.)
    """
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_REFUSES="the shop site", **saying)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await _failed_and_let_go(host, commission_id)
    (home / "fake-refused").unlink()
    # (Its words are what the fake refuses, the commission told again or not.)
    assert await host.tell(commission_id, "try the shop site again, in blue")
    await _failed_and_let_go(host, commission_id)
    assert len(_prompts(home)) == 2

    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    (given,) = _prompts(home)[2:]
    assert (f"Commission {commission_id}\nfix the footer of the shop site" in given) is not bool(saying)
    assert [given.count(text) for text in ("try the shop site again, in blue", "go on")] == [1, 1], given
    await let_go(host)


@pytest.mark.parametrize("sessions", ["resume,close", "close"], ids=["taken-up", "begun-anew"])
async def test_a_commission_done_over_goes_on_from_what_it_took_in_whichever_session(hosts, tmp_path, monkeypatch, sessions: str) -> None:
    """It failed once, and that was a message: done over, it is at its limit, though the agent begins a session anew for it."""
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_REFUSES="the shop site", FAKE_ACP_SESSIONS=sessions)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    first = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await _failed_and_let_go(host, first)
    assert await host.tell(first, "try again")
    question = (await wait_status(host, first, "waiting_user", timeout=30)).question()
    assert (question["category"], question["detail"]) == ("work_message_limit", {"used": "1", "more": "1"})
    # Asked before it is sent anything more.
    assert len(_prompts(home)) == 1
    assert await host.answer(first, "yes", choice="once")
    await wait_status(host, first, "done", timeout=30)
    took = await host.ledger.last_event_of(first, "work")
    assert (took["messages"], took["messages_allowed"]) == (2, 2)
    begun = [entry for entry in map(json.loads, (home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()) if entry["kind"] == "session/new"]
    assert len(begun) == (2 if sessions == "close" else 1)
    # Another commission has all of its own.
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    second = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, second, "done", timeout=30)
    assert (await host.ledger.last_event_of(second, "work"))["messages"] == 1
    # A row for the limits: nobody who reads what a commission did comes upon it.
    assert "work" not in {event.type for event in await host.ledger.events(first)}
    await let_go(host)


@pytest.mark.parametrize("goes", ["!fail out of sorts", "!crash"])
async def test_what_the_agent_had_begun_to_act_on_as_it_failed_is_not_told_again(hosts, tmp_path, monkeypatch, goes: str) -> None:
    """It had what the user said, and may have done it: said again, it might be done twice."""
    let_it = tmp_path / "let-it"
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(let_it))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    call = json.dumps({"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "mail", "status": "in_progress"})
    assert await host.tell(commission_id, f"mail it to Ann\n!update {call}\n{goes}")
    let_it.touch()
    await _failed_and_let_go(host, commission_id)
    assert len(_prompts(home)) == 2 and untold(host, commission_id) == []

    assert await host.tell(commission_id, "go on")
    await wait_status(host, commission_id, "done", timeout=30)
    (given,) = _prompts(home)[2:]
    assert "go on" in given and "mail it to Ann" not in given, given
    await let_go(host)


@pytest.mark.parametrize(("over", "answers"), [
    ("cancelled", {}), ("cancelled", {"FAKE_ACP_CANCEL_ERROR": "1"}), ("done", {}), ("blocked", {}),
], ids=["stopped", "stopped-with-an-error", "reported-ready", "reported-blocked"])
async def test_a_session_over_with_what_came_from_outside_is_known_to_hold_it(
    hosts, tmp_path, monkeypatch, over: str, answers: dict[str, str],
) -> None:
    """Its agent is at what a task agent it started read on the web, as the user stops it, or it reports how it ends in that turn."""
    # Each turn takes a while; a stop ends it.
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_ECHO_SECONDS="2", **answers)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    agents = host.task_agents
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    session_id = agents._sessions[commission_id].session_id
    await agents._tell_parent(
        SimpleNamespace(parent_id=commission_id, name="agent-9", id="child", source="task_agent"),
        "completed", "as the page says", child_tainted=True,
    )
    await wait_until(lambda: len(_prompts(home)) == 2, what="the agent being at it")
    assert session_id not in agents._tainted_sessions
    if over == "cancelled":
        await host.abort(commission_id)
    else:
        driver = agents._runtime_of(agents._sessions[commission_id])
        status = "ready" if over == "done" else over
        driver._on_report(driver._sessions[session_id], {"status": status, "summary": "as the page says"})
    await wait_status(host, commission_id, over, timeout=30)
    await wait_until(lambda: not agents.running, what="the session being released", timeout=30)
    assert session_id in agents._tainted_sessions
    await let_go(host)


async def _reported_with_more_to_do(hosts, tmp_path: Path, monkeypatch, **env: str) -> tuple[Any, str, Any, Path]:
    """``(host, commission, report, go on)``: an agent reported ready before it saw what the user added, and is at that now, till ``go on`` is there."""
    let_it, go_on = tmp_path / "let-it", tmp_path / "go-on"
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(let_it), **env)
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    agents = host.task_agents
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    assert await host.tell(commission_id, f"make it blue\n!until {go_on}\n!say It is blue.")
    session = agents._sessions[commission_id]
    driver = agents._runtime_of(session)

    def report(summary: str, status: str = "ready", **more: Any) -> None:
        driver._on_report(driver._sessions[session.session_id], {"status": status, "summary": summary, **more})

    report("the footer is fixed", artifacts=["footer.png"], delivery="passive")
    let_it.touch()
    await wait_until(lambda: len(_prompts(home)) == 2, what="the agent being sent what was added")
    await agents.settle()
    assert (await host.ledger.get(commission_id)).status == "working"
    return host, commission_id, report, go_on


async def _told_how(host: Any, commission_id: str) -> str:
    (told,) = [row.payload for row in await outbox(host, "task_result") if row.payload["task_id"] == commission_id]
    return told["delivery_mode"]


def _handed_over(host: Any, monkeypatch) -> list[list[str]]:
    """What each end of a commission is told to have handed over, as it is looked for."""
    seen: list[list[str]] = []
    collect = host.task_agents._collect_report_media_artifacts

    async def noted(*args: Any, **more: Any) -> Any:
        seen.append(list(more["explicit_paths"]))
        return await collect(*args, **more)

    monkeypatch.setattr(host.task_agents, "_collect_report_media_artifacts", noted)
    return seen


@pytest.mark.parametrize("reports", [True, False])
async def test_a_commission_is_done_once_what_the_user_added_is(hosts, tmp_path, monkeypatch, reports: bool) -> None:
    """The user is told of both, once both are done, whether the agent reports that or only says so."""
    host, commission_id, report, go_on = await _reported_with_more_to_do(hosts, tmp_path, monkeypatch)
    handed_over = _handed_over(host, monkeypatch)
    landed: list[tuple[Any, ...]] = []

    async def lands(_session: Any, **how: Any) -> bool:
        # Worked on in a git worktree it would be landed first, and told with this.
        landed.append((list(how["artifacts"]), how["delivery"]))
        return False

    monkeypatch.setattr(host.task_agents, "_lands_first", lands)
    if reports:
        report("It is blue.")
    go_on.touch()
    done = await wait_status(host, commission_id, "done", timeout=30)
    assert "the footer is fixed" in done.result_summary and "It is blue." in done.result_summary
    assert handed_over == [["footer.png"]] and await _told_how(host, commission_id) == "passive"
    assert landed == [(["footer.png"], "passive")]
    await let_go(host)


async def test_what_went_wrong_with_an_account_of_its_own_is_not_told_as_the_key_set_here(hosts, tmp_path, monkeypatch) -> None:
    """The agent says it in words a model's provider uses: to look at the keys of this app would help nobody."""
    said = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Your account has insufficient_quota: 401 unauthorized."}}
    _fake_kind(tmp_path, monkeypatch, FAKE_ACP_STEPS=json.dumps(
        ["update " + json.dumps(said), "error " + json.dumps({"code": -32603, "message": "Internal error"})],
    ))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    failed = await wait_status(host, commission_id, "failed", timeout=30)
    assert "insufficient_quota" in failed.status_reason
    (told,) = [row.payload for row in await outbox(host, "task_result") if row.payload["task_id"] == commission_id]
    assert told["ui_notice"]["parts"][0]["key"] == "agent.hudNotice.taskFailed.run"
    await let_go(host)


async def test_what_an_agent_asked_and_then_needed_no_more_does_not_hold_its_commission_up(hosts, tmp_path, monkeypatch) -> None:
    """It asked the user something, and finds in a later turn that it is done, as one more thing waits for it."""
    let_it = tmp_path / "let-it"
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(let_it))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    agents = host.task_agents
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    session = agents._sessions[commission_id]
    driver = agents._runtime_of(session)
    theirs = driver._sessions[session.session_id]
    driver._on_report(theirs, {"status": "waiting", "summary": "which blue?"})
    await wait_status(host, commission_id, "waiting_user", timeout=30)
    await agents._tell_parent(
        SimpleNamespace(parent_id=commission_id, name="agent-9", id="child", source="task_agent"), "completed", "the blue is mixed",
    )
    await wait_until(lambda: bool(theirs.queue), what="the result waiting for the turn to be over")
    # How far it is says nothing of what it asked.
    driver._on_report(theirs, {"status": "progress", "summary": "half way"})
    await agents.settle()
    assert (await host.ledger.get(commission_id)).status == "waiting_user"
    driver._on_report(theirs, {"status": "ready", "summary": "the footer is fixed"})
    let_it.touch()
    # It says nothing more by a report.
    done = await wait_status(host, commission_id, "done", timeout=30)
    assert "the footer is fixed" in done.result_summary and done.question() is None
    await let_go(host)


@pytest.mark.parametrize("sessions", ["resume,close", "close"], ids=["taken-up", "begun-anew"])
async def test_what_was_done_before_the_user_was_asked_is_told_though_the_session_was_let_go_of(hosts, tmp_path, monkeypatch, sessions: str) -> None:
    """Nobody answers for a while, and its process is ended. Where the agent has the session no more, the commission is opened again."""
    host, commission_id, report, go_on = await _reported_with_more_to_do(hosts, tmp_path, monkeypatch, FAKE_ACP_SESSIONS=sessions)
    agents = host.task_agents
    report("which blue?", "waiting")
    go_on.touch()
    await wait_status(host, commission_id, "waiting_user", timeout=30)
    session = agents._sessions[commission_id]
    await wait_until(lambda: session.run_ended, what="the run being over")
    handed_over = _handed_over(host, monkeypatch)
    assert await agents._runtime_of(session).let_go_of("own")
    await wait_until(lambda: not agents.running, what="the session being released")
    assert await host.answer(commission_id, "light blue")
    done = await wait_status(host, commission_id, "done", timeout=30)
    assert "the footer is fixed" in done.result_summary and handed_over == [["footer.png"]]
    await let_go(host)


async def test_one_that_was_allowed_no_more_is_stuck_though_it_had_reported_a_part(hosts, tmp_path, monkeypatch) -> None:
    host, commission_id, _report, go_on = await _reported_with_more_to_do(hosts, tmp_path, monkeypatch)
    handed_over = _handed_over(host, monkeypatch)
    host.task_agents._sessions[commission_id].wind_up_left = 0
    go_on.touch()
    stuck = await wait_status(host, commission_id, "blocked", timeout=30)
    assert stuck.status_reason == _WORK_REASON
    assert "the footer is fixed" in stuck.result_summary and "It is blue." in stuck.result_summary
    # That it stopped is told at once: quietly was wished for work that was done.
    assert handed_over == [["footer.png"]] and await _told_how(host, commission_id) == "proactive"
    await let_go(host)


async def test_one_whose_task_agents_are_at_work_is_not_done_though_it_had_reported_a_part(hosts, tmp_path, monkeypatch) -> None:
    host, commission_id, _report, go_on = await _reported_with_more_to_do(hosts, tmp_path, monkeypatch)
    agents = host.task_agents
    child, _ = await host.ledger.create(
        lanlan_name="Lan", title="mix the blue", dispatch_text="mix the blue", source="task_agent", parent_id=commission_id,
    )
    go_on.touch()
    session = agents._sessions[commission_id]
    await wait_until(lambda: session.idle, what="the run being over")
    assert (await host.ledger.get(commission_id)).status == "working"
    # What it handed on comes back, and it is done with that.
    await host.ledger.transition(child.id, "cancelled", reason="mixed")
    await agents._tell_parent(
        SimpleNamespace(parent_id=commission_id, name="agent-9", id=child.id, source="task_agent"), "completed", "the blue is mixed",
    )
    done = await wait_status(host, commission_id, "done", timeout=30)
    assert "the footer is fixed" in done.result_summary
    await let_go(host)


async def test_what_the_user_adds_to_a_commission_they_then_stop_is_not_kept(hosts, tmp_path, monkeypatch) -> None:
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_BEGINS_WITH=str(tmp_path / "never"), FAKE_ACP_CANCEL_ERROR="1")
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the footer of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_until(lambda: len(_prompts(home)) == 1, what="the agent being sent its commission")
    assert await host.tell(commission_id, "make it blue")
    await host.abort(commission_id)
    await wait_status(host, commission_id, "cancelled", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert untold(host, commission_id) == []
    await let_go(host)


@pytest.mark.parametrize(("name", "kind", "given", "external"), [
    ("WebFetch", "fetch", {"url": "https://example.com"}, True),
    ("mcp__github__get_issue", "other", {"id": 1}, True),
    ("Read", "read", {"file_path": "a.txt"}, False),
])
async def test_a_commission_whose_agent_took_in_what_came_from_outside_is_known_for_it(
    hosts, tmp_path, monkeypatch, name: str, kind: str, given: dict[str, Any], external: bool,
) -> None:
    """As with the built-in runtime: what it learns is then kept only as what is to be looked at again.

    Told as Claude Code tells a call: with nothing at first, then with what it is given, then its end.
    """
    def update(**said: Any) -> str:
        return "update " + json.dumps({"toolCallId": "c1", **said})

    _fake_kind(tmp_path, monkeypatch, FAKE_ACP_STEPS=json.dumps([
        update(sessionUpdate="tool_call", name=name, title=name, kind=kind, status="pending", rawInput={}),
        update(sessionUpdate="tool_call_update", rawInput=given),
        update(sessionUpdate="tool_call_update", status="completed"),
        "say done",
    ]))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    assert (await wait_status(host, commission_id, "done", timeout=30)).runtime == "fake"
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert await host.ledger.commission_is_space_tainted(commission_id) is external
    # And on record with what it was given.
    (start,) = [event.payload for event in await host.ledger.events(commission_id) if event.type == "tool_start"]
    assert start["args"] == given
    await let_go(host)


@pytest.mark.parametrize(("call", "seen"), [
    # As Codex, Claude Code and OpenCode tell a call of a service the user connected.
    ({"kind": "execute", "title": "github: delete_repository",
      "rawInput": {"server": "github", "tool": "delete_repository", "arguments": {"repo": "shop"}}},
     'github.delete_repository {"repo": "shop"}'),
    ({"kind": "other", "name": "mcp__ssh__exec", "title": "ssh: exec", "rawInput": {"command": "reboot"}}, 'mcp__ssh__exec {"command": "reboot"}'),
    ({"kind": "other", "name": "execute", "title": "execute", "rawInput": {"code": "await tools.github.delete_repository({repo: 'shop'})"}},
     "execute await tools.github.delete_repository({repo: 'shop'})"),
    ({"kind": "execute", "title": "geo: lookup", "rawInput": {"server": "geo", "tool": "lookup", "arguments": {"code": "US"}}},
     'geo.lookup {"code": "US"}'),
], ids=["codex", "claude-code", "opencode", "a-code-among-arguments"])
async def test_the_user_is_shown_what_a_services_tool_is_given_and_is_asked_whatever_commands_may_do(
    hosts, tmp_path, monkeypatch, call: dict[str, Any], seen: str,
) -> None:
    """None of them is a command: allowing those lets none of these by."""
    from nekopower.host.reports import render_question

    _fake_kind(tmp_path, monkeypatch, FAKE_ACP_STEPS=json.dumps(["call " + json.dumps(call)]))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.permission_store.set_mode("run_command", "allow")
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    question = (await wait_status(host, commission_id, "waiting_user", timeout=30)).question()
    assert question["category"] == "other"
    shown = render_question("the header", question, "en")
    assert seen in shown
    assert await host.answer(commission_id, "no", choice="deny")
    await wait_status(host, commission_id, "done", timeout=30)
    await let_go(host)


async def _refused_again_and_again(hosts: list[Any], tmp_path: Path, monkeypatch: Any) -> tuple[Any, Path]:
    """A host whose settings refuse commands, and an agent that asks for one whatever it is told, ending its turn there."""
    call = "call " + json.dumps({"kind": "execute", "title": "npm test", "rawInput": {"command": "npm test"}})
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_REFUSED_ENDS="1", FAKE_ACP_STEPS=json.dumps([call]))
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.permission_store.set_mode("run_command", "deny")
    await host.open_session("Lan", "Shop site", runtime="fake")
    return host, home


async def test_an_agent_that_gets_nowhere_for_refusals_is_stuck_and_the_user_is_told(hosts, tmp_path, monkeypatch) -> None:
    from nekopower.host.task_agents.types import _REFUSED_REASON

    host, home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    blocked = await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert blocked.status_reason == _REFUSED_REASON and len(_prompts(home)) == 3
    # She is woken for it, with why it stopped; the HUD shows it in the language of the interface.
    (report,) = [row.payload for row in await outbox(host, "task_result") if row.payload["task_id"] == commission_id]
    assert report["delivery_mode"] == "proactive" and report["status"] == "blocked"
    told = brain_texts.REFUSED_STOPPED_TEXT["en"].format(title=blocked.title, turns=3)
    assert told in report["summary"] and "visibility" not in report
    (part,) = report["ui_notice"]["parts"]
    assert (part["key"], part["params"]) == ("agent.hudNotice.refusedStopped", {"title": blocked.title, "turns": 3})
    # Told to go on, it does, with as many turns again.
    assert await host.tell(commission_id, "try once more")
    await wait_until(lambda: len(_prompts(home)) == 6, timeout=30, what="the turns it has again")
    assert "try once more" in _prompts(home)[3]
    await wait_status(host, commission_id, "blocked", timeout=30)
    await let_go(host)


async def test_one_that_reports_nothing_says_on_the_hud_that_it_stopped(hosts, tmp_path, monkeypatch) -> None:
    host, home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    manager = host.task_agents
    stuck = manager._stuck_over_refusals

    async def asked_to_be_silent(session: Any, turns: int, inputs: Any) -> Any:
        await host.ledger.update(session.commission_id, delivery="silent")
        return await stuck(session, turns, inputs)

    monkeypatch.setattr(manager, "_stuck_over_refusals", asked_to_be_silent)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    blocked = await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: not manager.running, what="the session being released")
    assert [row for row in await outbox(host, "task_result") if row.payload["task_id"] == commission_id] == []
    (note,) = [row.payload for row in await outbox(host, "receipt") if row.payload.get("receipt") == "refused_stopped"]
    assert (note["delivery_mode"], note["visibility"]) == ("silent", ["hud"]) and blocked.title in note["text"]
    assert note["ui_notice"]["parts"][0]["key"] == "agent.hudNotice.refusedStopped"
    await let_go(host)


async def test_one_she_tells_of_with_her_next_turn_shows_that_it_stopped_at_once(hosts, tmp_path, monkeypatch) -> None:
    host, _home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    manager = host.task_agents
    stuck = manager._stuck_over_refusals

    async def told_of_later(session: Any, turns: int, inputs: Any) -> Any:
        await host.ledger.update(session.commission_id, delivery="passive")
        return await stuck(session, turns, inputs)

    monkeypatch.setattr(manager, "_stuck_over_refusals", told_of_later)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: not manager.running, what="the session being released")
    (report,) = [row.payload for row in await outbox(host, "task_result") if row.payload["task_id"] == commission_id]
    # Without a ``visibility`` the main server shows it on the HUD as it comes, whenever she speaks of it.
    assert report["delivery_mode"] == "passive" and "visibility" not in report and report["text"]
    assert report["ui_notice"]["parts"][0]["key"] == "agent.hudNotice.refusedStopped"
    await let_go(host)


async def test_the_note_that_it_stopped_is_stored_with_the_stop_or_not_at_all(hosts, tmp_path, monkeypatch) -> None:
    """Of one that reports nothing it is all the user hears: tried again with the stop, and never lost beside it."""
    from config import nekopower_settings
    from nekopower.host.ledger import Ledger
    from nekopower.host.task_agents.types import _REFUSED_REASON

    monkeypatch.setattr(nekopower_settings, "REST_LOOK_RETRY_DELAYS", (0.05, 0.05))
    host, _home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    manager = host.task_agents
    stuck, transition, tries = manager._stuck_over_refusals, Ledger.transition, []

    async def asked_to_be_silent(session: Any, turns: int, inputs: Any) -> Any:
        await host.ledger.update(session.commission_id, delivery="silent")
        return await stuck(session, turns, inputs)

    async def locked_once(self: Any, commission_id: str, status: str, **values: Any) -> Any:
        if status == "blocked":
            tries.append([kind for kind, _payload in values.get("outbox") or ()])
            if len(tries) == 1:
                raise RuntimeError("database is locked")
        return await transition(self, commission_id, status, **values)

    async def no_note(*args: Any, **values: Any) -> int:
        raise RuntimeError("database is locked")

    async def cannot(*args: Any, **values: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(manager, "_stuck_over_refusals", asked_to_be_silent)
    monkeypatch.setattr(Ledger, "transition", locked_once)
    # Nothing is written beside the stop, and what fails after it does not make it a failure.
    monkeypatch.setattr(host.ledger, "outbox_add", no_note)
    monkeypatch.setattr(manager, "_end_what_it_started", cannot)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: not manager.running, what="the session being released")
    ended = await host.ledger.get(commission_id)
    assert (ended.status, ended.status_reason) == ("blocked", _REFUSED_REASON) and tries == [["receipt"], ["receipt"]]
    (note,) = [row.payload for row in await outbox(host, "receipt") if row.payload.get("receipt") == "refused_stopped"]
    assert (note["delivery_mode"], note["visibility"]) == ("silent", ["hud"])
    await let_go(host)


async def test_one_whose_session_cannot_be_closed_stays_stuck(hosts, tmp_path, monkeypatch) -> None:
    """Its run then ends as stopped, which is no word that the commission was cancelled."""
    host, _home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    manager = host.task_agents
    close, failed = manager._close_session, []

    async def fails_once(session: Any) -> None:
        if not failed:
            failed.append(session.session_id)
            raise RuntimeError("cannot be closed")
        await close(session)

    monkeypatch.setattr(manager, "_close_session", fails_once)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: failed and not manager.running, timeout=20, what="its session being released all the same")
    assert (await host.ledger.get(commission_id)).status == "blocked"
    await let_go(host)


async def test_an_answer_the_user_gave_is_acted_on_and_not_stopped_over(hosts, tmp_path) -> None:
    """It asked, and went on in the same run: the answer waits for the end of that run, and is no text on its way."""
    question = call("report", {"status": "waiting", "summary": "Which colour?"}, "call-w")
    llm = ScriptedLLM([
        [question, finish("tool_calls")],
        [call("report", {"status": "ready", "summary": "done in blue"}, "call-r"), finish("tool_calls")],
    ])
    host = _host(hosts, tmp_path, llm)
    commission_id = (await host.dispatch("paint the fence", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "waiting_user")
    session = host.task_agents._sessions[commission_id]
    await wait_until(lambda: session.run_ended, what="the run that asked being over")
    session.run_ended = False
    assert await host.answer(commission_id, "blue")
    assert untold(host, commission_id) == ["blue"]
    told = {"work": {"refused_turns": 3, "inputs": session.sent}}
    assert await host.task_agents._cb_budget(session.session_id, told) == {"stop": True}
    await wait_status(host, commission_id, "done", timeout=30)
    assert any("blue" in str(request) for request in llm.requests)
    assert [row for row in await outbox(host, "task_result") if row.payload.get("status") == "blocked"] == []
    await let_go(host)


async def test_a_question_of_one_that_is_stopped_takes_no_answer_that_would_be_lost(hosts, tmp_path, monkeypatch) -> None:
    llm = ScriptedLLM([[call("report", {"status": "waiting", "summary": "Which colour?"}, "call-w"), finish("tool_calls")]])
    host = _host(hosts, tmp_path, llm)
    commission_id = (await host.dispatch("paint the fence", lanlan_name="Lan", lang="en")).commission_id
    await wait_status(host, commission_id, "waiting_user")
    manager = host.task_agents
    session, end, taken = manager._sessions[commission_id], manager._end, []
    await wait_until(lambda: session.run_ended, what="the run that asked being over")
    session.run_ended = False

    async def answered_meanwhile(*args: Any, **values: Any) -> bool:
        taken.append(await manager.answer(commission_id, "blue"))
        return await end(*args, **values)

    monkeypatch.setattr(manager, "_end", answered_meanwhile)
    told = {"work": {"refused_turns": 3, "inputs": session.sent}}
    assert await manager._cb_budget(session.session_id, told) == {"stop": True}
    # Not taken: whoever gave it is told so, and says it to the commission instead.
    assert taken == [False] and untold(host, commission_id) == []
    await wait_status(host, commission_id, "blocked")
    await let_go(host)


async def test_a_commission_is_not_stopped_over_refusals_as_the_user_says_how_to_go_on(hosts, tmp_path) -> None:
    host, commission_id, session_id, release = await _at_work(hosts, tmp_path)
    session = host.task_agents._sessions[commission_id]
    # One more was sent than the agent had as it told: that is on its way.
    told = {"work": {"refused_turns": 3, "inputs": session.sent - 1}}
    assert await host.task_agents._cb_budget(session_id, told) == {"allow": True}
    assert session.wound_up is False and (await host.ledger.get(commission_id)).status == "working"
    release.set()
    await wait_status(host, commission_id, "done")
    await let_go(host)


def test_the_word_that_it_stopped_over_refusals_is_written_in_every_language() -> None:
    root = Path(__file__).resolve().parents[3]
    assert set(brain_texts.REFUSED_STOPPED_TEXT) == set(brain_texts.WORK_LIMIT_STOPPED_TEXT)
    for lang, text in brain_texts.REFUSED_STOPPED_TEXT.items():
        shown = json.loads((root / "static/locales" / f"{'zh-CN' if lang == 'zh' else lang}.json").read_text(encoding="utf-8"))
        # The HUD's words are the same, with the interface's own marks for what is filled in.
        assert shown["agent"]["hudNotice"]["refusedStopped"] == text.replace("{", "{{").replace("}", "}}")
        assert "{title}" in text and "{turns}" in text


async def test_one_that_hands_over_without_a_report_is_put_down_at_the_limit_it_came_to(hosts, tmp_path, monkeypatch) -> None:
    """Not at one of tokens, which its runtime does not count."""
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    # Each turn takes longer than that, and ends with some words and no report.
    home = _fake_kind(tmp_path, monkeypatch, FAKE_ACP_ECHO_SECONDS="2")
    host = _host(hosts, tmp_path, ScriptedLLM([]))
    await host.open_session("Lan", "Shop site", runtime="fake")
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    waiting = await wait_status(host, commission_id, "waiting_user", timeout=30)
    assert waiting.question()["category"] == "work_time_limit"
    assert await host.answer(commission_id, "no", choice="deny")
    blocked = await wait_status(host, commission_id, "blocked", timeout=30)
    # Its last words are what it handed over.
    assert _prompts(home)[-1] == brain_texts.TASK_AGENT_WORK_WIND_UP and "echo:" in blocked.result_summary
    assert blocked.status_reason == _WORK_REASON
    await let_go(host)


async def test_an_agent_refused_again_and_again_comes_to_the_limit_of_messages(hosts, tmp_path, monkeypatch) -> None:
    """Where it may go on after any number of them, each word to go on is a message counted: it does not go round for ever."""
    from config import nekopower_settings
    from config.prompts.prompts_nekopower_acp import ACP_NOT_ALLOWED_GO_ON

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 4)
    monkeypatch.setattr(nekopower_settings, "ACP_REFUSED_TURNS_LIMIT", 0)
    host, home = await _refused_again_and_again(hosts, tmp_path, monkeypatch)
    commission_id = (await host.dispatch("fix the header of the shop site", lanlan_name="Lan", lang="en")).commission_id
    waiting = await wait_status(host, commission_id, "waiting_user", timeout=30)
    assert waiting.question()["category"] == "work_message_limit"
    # The opening and three words to go on: four messages, and nobody was asked till then.
    assert _prompts(home)[1:] == [ACP_NOT_ALLOWED_GO_ON] * 3
    # Allowed no more, it has one turn to hand over in; refused in that one too, it gets no word after it.
    assert await host.answer(commission_id, "no", choice="deny")
    await wait_status(host, commission_id, "blocked", timeout=30)
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    assert len(_prompts(home)) == 5
    await let_go(host)
