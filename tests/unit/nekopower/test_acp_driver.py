"""The generic ACP driver (``nekopower/acp/driver.py``), against the fake agent of ``fake_acp.py``.

Design document ``02``, section 12: how each capability an agent lacks is
done without; that a permission is answered by the kind of the option and
never ``allow_always``; how a call is classified; both ways the host's tools
reach an agent; what is replayed is not told; one session to a process; and
the limits of a commission in an agent that does not report its tokens.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings
from nekopower.acp.catalog import Cautious, Detect, Kind
from nekopower.acp.driver import NOTE_FILE, AcpLaunch, AcpRuntime
from nekopower.acp.errors import AcpSessionUnread
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.protocol import ModelConfig, TaskAgentSpec
from tests.unit.nekopower.fakes import Recorder
from tests.unit.nekopower.fakes import make_spec as _make_spec
from tests.support.loop_waits import wait_until

pytestmark = pytest.mark.integration_serial

FAKE = Path(__file__).with_name("fake_acp.py")
KIND = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none")


def make_spec(tmp_path: Path, session_id: str = "s1", **overrides: Any) -> TaskAgentSpec:
    overrides.setdefault("model", ModelConfig(model="fake-model", base_url="http://127.0.0.1:9/v1", api_key="test-key"))
    return _make_spec(tmp_path, session_id, **overrides)


class Agent:
    """A driver whose agent is the fake, with what the fake was asked."""

    def __init__(
        self, tmp_path: Path, host: Any = None, *, kind: Kind = KIND, idle: float | None = None, replaceable: bool = False,
        **environment: str,
    ) -> None:
        self.home = tmp_path / "agent-home"
        self.events = Recorder()
        self.launches = 0
        # The program there is now: another one, once it is replaced.
        self.program = "the first"

        def launch() -> AcpLaunch:
            self.launches += 1
            return AcpLaunch(argv=(sys.executable, str(FAKE)), env={"FAKE_ACP_HOME": str(self.home)}, path=self.program)

        self.runtime = AcpRuntime(
            self.events, host, name=kind.display, kind=kind, launch=launch, idle_exit_seconds=idle,
            superseded=(lambda started: started.path != self.program) if replaceable else None,
            environment={**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", **environment},
        )

    def record(self, kind: str | None = None) -> list[dict[str, Any]]:
        try:
            lines = (self.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows = [json.loads(line) for line in lines if line.strip()]
        return [row for row in rows if kind is None or row["kind"] == kind]

    async def started(self, spec: TaskAgentSpec) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.start(spec)
        return await self.events.wait_for(
            lambda event: event["type"] in ("started", "error") and event["session_id"] == spec.session_id, start=position
        )

    async def run(self, session_id: str, text: str, timeout: float = 20.0, *, opening: bool = False) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.prompt(session_id, text, opening=opening)
        return await self.events.wait_ended(session_id, timeout, start=position)


async def _outlasts_its_answer(driver: Agent, seconds: float) -> None:
    """For a call of a host tool: go on for so long after it was answered that it takes longer (``ACP_TOOL_CALL_SECONDS``).

    Not for a number of seconds from its start: a machine that stands still lets those pass before the call's time is up.
    """
    before = len(driver.record("host-call"))
    await wait_until(lambda: len(driver.record("host-call")) > before, 30)
    await asyncio.sleep(seconds)


@pytest.fixture
async def agent(tmp_path: Path):
    made: list[Agent] = []

    def make(host: Any = None, **options: Any) -> Agent:
        made.append(Agent(tmp_path, host, **options))
        return made[-1]

    yield make
    for item in made:
        await item.runtime.shutdown()


def _texts(events: Recorder, session_id: str = "s1") -> str:
    return "".join(event["delta"] for event in events.of("text", session_id))


def _call(**spec: Any) -> str:
    return "!call " + json.dumps(spec)


def _late_then(sent: str, said: str) -> bool:
    """Whether a prompt brings what came of ``note_lesson`` late, once, and then what the host said."""
    head = "[From the host] The result of your earlier call of note_lesson"
    return sent.count(head) == 1 and sent.rfind(said) > sent.find(head) and sent.endswith(said)


# ---------------------------------------------------------------------------
# A session's life
# ---------------------------------------------------------------------------


async def test_a_session_starts_takes_work_and_ends(tmp_path: Path, agent) -> None:
    async def anything(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    callbacks = {name: anything for name in ("report", "note_lesson", "web_search", "subagent_start", "session_list")}
    driver = agent(HostCallbacks(**callbacks))
    spec = make_spec(tmp_path, instructions="Commission: tidy the desk.")
    started = await driver.started(spec)
    assert started["type"] == "started" and started["resumed"] is False
    # The three of the host's tools an agent of another maker is handed, and no other.
    assert set(started["tools"]) <= {"note_lesson", "report", "web_search"} and "report" in started["tools"]

    ended = await driver.run("s1", "hello")
    assert ended["reason"] == "completed" and ended["inputs"] == 1
    first = driver.record("session/prompt")[0]["text"]
    # What the host tells the commission heads the first message, with how to use its tools.
    assert first.startswith("[From the host, for this commission]\nCommission: tidy the desk.")
    assert 'The tools of the MCP server named "host"' in first and first.endswith("[Your work]\nhello")
    assert ended["text"] == f"echo: {first}"
    # Said once: the next message is the work alone.
    await driver.run("s1", "again")
    assert driver.record("session/prompt")[1]["text"] == "again"
    # Started as a client that reads and writes nothing for it.
    initialize = driver.record("initialize")[0]["params"]
    assert initialize["protocolVersion"] == 1 and initialize["clientCapabilities"]["terminal"] is False
    note = json.loads(Path(spec.session_dir, NOTE_FILE).read_text(encoding="utf-8"))
    created = driver.record("session/new")[0]
    assert (note["runtime"], note["session"], note["workdir"], note["briefed"]) == ("Fake", created["session"], spec.workdir, True)
    assert note["version"] == "9.9.9"


async def test_a_session_is_taken_up_by_resume_where_the_agent_has_it(tmp_path: Path, agent) -> None:
    driver = agent()
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "!say first")
    await driver.runtime.shutdown()

    again = await driver.started(spec)
    assert again["resumed"] is True
    assert [row["method"] for row in driver.record("take-up")] == ["session/resume"]


async def test_a_session_is_loaded_where_it_cannot_be_resumed_and_what_is_replayed_is_not_told(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_SESSIONS="load,close")
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "!say the first answer")
    await driver.runtime.shutdown()
    position = len(driver.events.events)

    again = await driver.started(spec)
    assert again["resumed"] is True
    assert [row["method"] for row in driver.record("take-up")] == ["session/load"]
    # The history came back as updates before the answer: none of it is told again.
    assert driver.events.of("text")[position:] == [] and [e for e in driver.events.events[position:] if e["type"] == "text"] == []
    await driver.run("s1", "!say the second")
    assert _texts(driver.events).endswith("the second")


async def test_without_a_way_to_take_a_session_up_it_begins_anew(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_SESSIONS="close")
    spec = make_spec(tmp_path, instructions="Commission: tidy the desk.")
    await driver.started(spec)
    await driver.run("s1", "!say first")
    old = json.loads(Path(spec.session_dir, NOTE_FILE).read_text(encoding="utf-8"))["session"]
    await driver.runtime.shutdown()

    again = await driver.started(spec)
    assert again["resumed"] is False and driver.record("take-up") == []
    note = json.loads(Path(spec.session_dir, NOTE_FILE).read_text(encoding="utf-8"))
    assert note["session"] != old and note["previous"] == [old]
    # Begun anew, it is told what the host tells it again.
    await driver.run("s1", "second")
    assert driver.record("session/prompt")[-1]["text"].startswith("[From the host, for this commission]")


async def test_another_protocol_version_cannot_be_used(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_VERSION="2")
    refused = await driver.started(make_spec(tmp_path))
    assert refused["type"] == "error" and refused["command"] == "start"
    assert "speaks ACP version 2" in refused["message"]


async def test_an_agent_that_is_not_signed_in_says_so(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_AUTH="required")
    refused = await driver.started(make_spec(tmp_path))
    assert refused["type"] == "error" and "Fake is not signed in: sign in with its own program" in refused["message"]


async def test_a_session_is_set_to_the_kinds_most_careful_mode(tmp_path: Path, agent) -> None:
    kind = dataclasses.replace(KIND, cautious=Cautious(modes=("ask-everything",)))
    driver = agent(kind=kind, FAKE_ACP_MODES="do-anything,ask-everything")
    await driver.started(make_spec(tmp_path))
    assert [row["mode"] for row in driver.record("session/set_mode")] == ["ask-everything"]
    await driver.run("s1", "!mode do-anything")
    assert driver.record("session/prompt")[0]["mode"] == "ask-everything"
    # Switched by itself out of it: told, as asking about less.
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["level"], notice["params"]) == ("mode_changed", "warn", {"mode": "do-anything"})


async def test_a_session_said_to_be_in_the_careful_mode_is_set_to_it_all_the_same(tmp_path: Path, agent) -> None:
    """The mode it says it is in is a name: Codex begins one it calls read-only with a reviewer of its own to answer what it asks."""
    kind = dataclasses.replace(KIND, cautious=Cautious(modes=("ask-everything",)))
    driver = agent(kind=kind, FAKE_ACP_MODES="ask-everything,do-anything")
    spec = make_spec(tmp_path)
    await driver.started(spec)
    assert [row["mode"] for row in driver.record("session/set_mode")] == ["ask-everything"]
    # And once more where it is taken up in another process.
    await driver.runtime.shutdown()
    assert (await driver.started(spec))["resumed"] is True
    assert [row["mode"] for row in driver.record("session/set_mode")] == ["ask-everything"] * 2


async def test_what_a_kind_is_to_be_told_of_the_folder_goes_with_its_process_and_its_sessions(tmp_path: Path, agent) -> None:
    kind = dataclasses.replace(
        KIND, sessions_per_process=1,
        cautious=Cautious(settings=("FAKE_ACP_SETTINGS", lambda workdir: {"folder": workdir}), session_meta={"fake": {"folder": "unread"}}),
    )
    driver = agent(kind=kind, FAKE_ACP_SETTINGS='{"mine": 1, "folder": "any"}')
    spec = make_spec(tmp_path)
    await driver.started(spec)
    assert json.loads(driver.record("initialize")[-1]["settings"]) == {"mine": 1, "folder": spec.workdir}
    assert driver.record("session/new")[-1]["meta"] == {"fake": {"folder": "unread"}}
    # And where it is taken up in another process.
    await driver.runtime.shutdown()
    assert (await driver.started(spec))["resumed"] is True
    assert driver.record("session/resume")[-1]["meta"] == {"fake": {"folder": "unread"}}


async def test_a_kind_with_nothing_to_be_told_is_sent_nothing_more(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    assert driver.record("session/new")[-1]["meta"] is None and driver.record("initialize")[-1]["settings"] is None


async def test_an_agent_without_the_careful_mode_is_not_used(tmp_path: Path, agent) -> None:
    kind = dataclasses.replace(KIND, cautious=Cautious(modes=("ask-everything",)))
    driver = agent(kind=kind, FAKE_ACP_MODES="do-anything")
    refused = await driver.started(make_spec(tmp_path))
    assert refused["type"] == "error" and "offers none of the modes" in refused["message"]


async def test_a_kind_of_one_session_a_process_gets_a_process_each_started_where_it_works(tmp_path: Path, agent) -> None:
    driver = agent(kind=dataclasses.replace(KIND, sessions_per_process=1))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, second = make_spec(tmp_path / "a"), make_spec(tmp_path / "b", "s2")
    await driver.started(first)
    await driver.started(second)
    rows = driver.record("initialize")
    assert len({row["pid"] for row in rows}) == 2 and len(driver.runtime.process_ids) == 2
    assert {os.path.normcase(row["cwd"]) for row in rows} == {os.path.normcase(first.workdir), os.path.normcase(second.workdir)}
    # Closed, its process goes with it.
    position = len(driver.events.events)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    for _ in range(200):
        if len(driver.runtime.process_ids) == 1:
            break
        await asyncio.sleep(0.02)
    assert len(driver.runtime.process_ids) == 1


async def test_who_comes_after_the_program_was_replaced_gets_the_new_one_and_who_was_there_goes_on(tmp_path: Path, agent) -> None:
    driver = agent(replaceable=True)
    await driver.started(make_spec(tmp_path))
    await driver.started(make_spec(tmp_path, "s2"))
    assert driver.launches == 1
    (old,) = driver.runtime.process_ids

    driver.program = "the second"
    # The one after finds the new process there, and shares it.
    await driver.started(make_spec(tmp_path, "s3"))
    await driver.started(make_spec(tmp_path, "s4"))
    assert driver.launches == 2 and old not in driver.runtime.process_ids
    before = driver.runtime._sessions["s1"].process
    assert before is driver.runtime._sessions["s2"].process and before.connection.pid == old
    assert (await driver.run("s1", "!say still here"))["reason"] == "completed"

    # It ends with the last who was in it, and nobody else with it.
    for session_id in ("s1", "s2"):
        assert before.connection.alive
        position = len(driver.events.events)
        await driver.runtime.close(session_id)
        await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    for _ in range(200):
        if not before.connection.alive:
            break
        await asyncio.sleep(0.02)
    assert not before.connection.alive
    assert (await driver.run("s3", "!say here too"))["reason"] == "completed" and driver.launches == 2


async def test_a_process_nobody_is_in_makes_room_for_one_of_the_new_program(tmp_path: Path, agent) -> None:
    driver = agent(replaceable=True)
    await driver.runtime.prepare(make_spec(tmp_path).model)
    (old,) = driver.runtime.process_ids
    driver.program = "the second"
    await driver.started(make_spec(tmp_path))
    assert driver.launches == 2 and len(driver.runtime.process_ids) == 1 and old not in driver.runtime.process_ids


async def test_a_process_that_ends_ends_its_sessions_which_are_taken_up_later(tmp_path: Path, agent) -> None:
    driver = agent()
    spec = make_spec(tmp_path)
    await driver.started(spec)
    ended = await driver.run("s1", "!crash")
    assert ended["reason"] == "error"
    again = await driver.started(spec)
    assert again["resumed"] is True and driver.launches == 2


_CALLS = '!update {{"sessionUpdate": "{kind}", "toolCallId": "{id}", "title": "a tool", "status": "{status}"}}\n'


@pytest.mark.parametrize("kind", ["tool_call", "tool_call_update"])
async def test_a_call_told_of_between_two_turns_is_no_act_of_the_next(tmp_path: Path, agent, kind: str) -> None:
    """A helper that goes on by itself calls something while nothing is under way, and is told of again in the next turn."""
    driver = agent()
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one")
    call = {"toolCallId": "beside", "title": "a tool", "status": "in_progress"}
    driver.runtime._on_update(driver.runtime._sessions["s1"], {"sessionUpdate": kind, **call})
    goes_on = _CALLS.format(kind="tool_call_update", id="beside", status="in_progress")
    ended = await driver.run("s1", f"{goes_on}!fail out of sorts")
    assert (ended["reason"], ended["worked_on"]) == ("error", [])
    # Begun under its id in a turn, and not over as that ends: of that turn from then on, and of none after it.
    begins = _CALLS.format(kind="tool_call", id="beside", status="in_progress")
    ended = await driver.run("s1", f"{begins}!fail out of sorts")
    assert (ended["reason"], ended["worked_on"]) == ("error", [3])
    ended = await driver.run("s1", f"{goes_on}!fail out of sorts")
    assert (ended["reason"], ended["worked_on"]) == ("error", [])


async def test_an_agent_that_asks_whether_it_may_has_begun_to_act(tmp_path: Path, agent) -> None:
    """Also where it told of no call before it asked."""
    driver = agent(HostCallbacks(decide_permission=_refuse))
    await driver.started(make_spec(tmp_path))
    gate = tmp_path / "gate"
    await driver.runtime.prompt("s1", f"!until {gate}\n!fail out of sorts")
    async with asyncio.timeout(20):
        while not driver.record("session/prompt"):
            await asyncio.sleep(0.01)
    session = driver.runtime._sessions["s1"]
    await driver.runtime._on_request(session.process, "session/request_permission", {
        "sessionId": session.agent_id,
        "toolCall": {"toolCallId": "c1", "title": "npm test", "kind": "execute", "rawInput": {"command": "npm test"}},
        "options": [{"optionId": "no", "name": "no", "kind": "reject_once"}],
    })
    gate.touch()
    ended = await driver.events.wait_ended("s1")
    assert (ended["reason"], ended["worked_on"]) == ("error", [1])
    # It was a call of that turn: told of again in the next, it is no act of that one.
    late = _CALLS.format(kind="tool_call_update", id="c1", status="completed")
    ended = await driver.run("s1", f"{late}!fail out of sorts")
    assert (ended["reason"], ended["worked_on"]) == ("error", [])


@pytest.mark.parametrize("goes", ["!fail out of sorts", "!crash"])
@pytest.mark.parametrize(("begins", "worked_on"), [
    ("", []),
    # Words alone: some say what went wrong so, before the turn fails.
    ("!say The service is busy.\n", []), ("!think let me see\n", []),
    (_CALLS.format(kind="tool_call", id="new", status="pending"), [2]),
    (_CALLS.format(kind="tool_call", id="new", status="completed"), [2]),
    (_CALLS.format(kind="tool_call_update", id="new", status="in_progress"), [2]),
    (_CALLS.format(kind="tool_call_update", id="new", status="completed"), [2]),
    # Its ids may begin anew with each turn.
    (_CALLS.format(kind="tool_call", id="over", status="pending"), [2]),
    # Of a call of the turn before, which went on beside this one, or was over then.
    (_CALLS.format(kind="tool_call_update", id="on", status="in_progress"), []),
    (_CALLS.format(kind="tool_call_update", id="on", status="completed"), []),
    (_CALLS.format(kind="tool_call_update", id="over", status="completed"), []),
    # Told of more than once, too.
    (_CALLS.format(kind="tool_call_update", id="on", status="in_progress") * 2, []),
    (_CALLS.format(kind="tool_call_update", id="on", status="in_progress")
     + _CALLS.format(kind="tool_call_update", id="on", status="completed"), []),
    (_CALLS.format(kind="tool_call_update", id="over", status="completed") * 2, []),
], ids=["no-sign", "words", "a-thought", "a-call", "a-call-that-is-over", "a-call-begun-by-an-update", "a-call-told-of-as-it-ends", "a-call-by-an-old-id", "goes-on", "ends-late", "ended-twice",
    "goes-on-and-on", "goes-on-and-ends", "ended-three-times"])
async def test_a_failed_run_says_which_texts_the_agent_had_begun_to_act_on(
    tmp_path: Path, agent, begins: str, worked_on: list[int], goes: str,
) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    one = "one\n" + "".join(
        _CALLS.format(kind="tool_call", id=call, status=status) for call, status in (("on", "in_progress"), ("over", "completed"))
    )
    ended = await driver.run("s1", one)
    assert (ended["worked_on"], ended["open_inputs"]) == ([], [])
    gate = tmp_path / "gate"
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", f"{begins}!until {gate}\n{goes}")
    async with asyncio.timeout(20):
        while len(driver.record("session/prompt")) < 2:
            await asyncio.sleep(0.01)
    # Said meanwhile, for a turn that never comes: a run that failed goes on with nothing of itself.
    await driver.runtime.steer("s1", "three")
    gate.touch()
    ended = await driver.events.wait_ended("s1", start=position)
    # (Whether it is in its conversation is not known, either way.)
    assert (ended["reason"], ended["worked_on"], ended["open_inputs"]) == ("error", worked_on, [2])
    await asyncio.sleep(0.1)
    assert len(driver.record("session/prompt")) == 2
    assert [event["inputs"] for event in driver.events.of("taken")] == [1]


async def test_what_comes_while_a_turn_is_under_way_waits_for_the_next(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    gate = tmp_path / "gate"
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", f"!until {gate}")
    await asyncio.sleep(0.3)
    await driver.runtime.follow_up("s1", "one more")
    gate.write_text("go", encoding="utf-8")
    ended = await driver.events.wait_ended("s1", start=position)
    assert ended["inputs"] == 2
    assert [row["text"] for row in driver.record("session/prompt")][-1] == "one more"


async def test_what_waits_for_the_next_turn_is_given_back_and_what_the_agent_was_handed_is_not(tmp_path: Path, agent) -> None:
    """It is the agent's as it leaves the queue, and that is told then: that the agent has it only once the turn is over."""
    driver = agent()
    await driver.started(make_spec(tmp_path))
    gate, second = tmp_path / "gate", tmp_path / "second"
    position = len(driver.events.events)
    withdraw = driver.runtime.withdraw
    await driver.runtime.prompt("s1", f"!until {gate}", serial=1)
    await driver.events.wait_for(lambda event: event["type"] == "handed")
    # (The same words twice: which of them is meant is told by the number.)
    for serial, text in ((2, "one more"), (3, "one more"), (4, f"!until {second}")):
        await driver.runtime.steer("s1", text, serial=serial)
    for serial in (1, 3, 3, 9):
        await withdraw("s1", serial)
    told = [(event["serial"], event["done"]) for event in driver.events.events if event["type"] == "withdrawn"]
    assert told == [(1, False), (3, True), (3, False), (9, False)]
    gate.write_text("go", encoding="utf-8")
    handed = await driver.events.wait_for(lambda event: event["type"] == "handed" and event["inputs"] != [1])
    assert handed["inputs"] == [2, 4]
    before = [event["inputs"] for event in driver.events.events if event["type"] == "taken"]
    await withdraw("s1", 4)
    assert before == [1] and [event for event in driver.events.events if event["type"] == "withdrawn"][-1]["done"] is False
    second.write_text("go", encoding="utf-8")
    ended = await driver.events.wait_ended("s1", start=position)
    assert ended["inputs"] == 4 and driver.record("session/prompt")[-1]["text"].count("one more") == 1
    # With no turn under way, what is queued is what the next one is made for.
    third = tmp_path / "third"
    position = len(driver.events.events)
    await driver.runtime.steer("s1", f"!until {third}", serial=5)
    await withdraw("s1", 5)
    refused = [event for event in driver.events.events if event["type"] == "withdrawn"][-1]
    assert (refused["serial"], refused["done"]) == (5, False)
    third.write_text("go", encoding="utf-8")
    await driver.events.wait_ended("s1", start=position)


async def test_an_agent_that_stops_where_it_was_refused_is_told_to_go_on_without(tmp_path: Path, agent) -> None:
    """Codex and OpenCode end their turn at a refusal: the commission would be put down as stopped, with no word of what is not done."""
    from config.prompts.prompts_nekopower_acp import ACP_NOT_ALLOWED_GO_ON

    async def refuse(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"allow": False}

    driver = agent(HostCallbacks(decide_permission=refuse), FAKE_ACP_REFUSED_ENDS="1")
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", _call(kind="execute", rawInput={"command": "node --version"}))
    assert [row["text"] for row in driver.record("session/prompt")][1:] == [ACP_NOT_ALLOWED_GO_ON]
    # The word is the driver's own: the host's one text is what was taken.
    assert (ended["reason"], ended["inputs"]) == ("completed", 1) and ACP_NOT_ALLOWED_GO_ON in ended["text"]
    # It stops by itself in a later turn, with nothing refused in it: stopped, as before.
    ended = await driver.run("s1", "!stop")
    assert ended["reason"] == "aborted" and len(driver.record("session/prompt")) == 3


async def _refuse(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"allow": False}


_REFUSED = _call(kind="execute", rawInput={"command": "npm test"})
_REFUSED_AGAIN = {"FAKE_ACP_REFUSED_ENDS": "1", "FAKE_ACP_STEPS": json.dumps([_REFUSED[1:]])}


async def test_an_agent_refused_turn_after_turn_is_not_told_to_go_on_for_ever(tmp_path: Path, agent) -> None:
    from config.prompts.prompts_nekopower_acp import ACP_NOT_ALLOWED_GO_ON

    asked, budget = _budget([{"stop": True}, {"stop": True}])
    driver = agent(HostCallbacks(decide_permission=_refuse, budget=budget), **_REFUSED_AGAIN)
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "one", opening=True)
    # Three turns that ended so: two words to go on, and then the host is told.
    assert [row["text"] for row in driver.record("session/prompt")][1:] == [ACP_NOT_ALLOWED_GO_ON] * 2
    assert asked == [{"refused_turns": 3, "inputs": 1}] and ended["reason"] == "aborted"
    # Said something to, it has as many again.
    ended = await driver.run("s1", "two")
    assert len(driver.record("session/prompt")) == 6 and len(asked) == 2
    assert asked[1] == {"refused_turns": 3, "inputs": 2} and ended["reason"] == "aborted"


async def test_a_turn_that_ends_as_it_should_begins_the_count_of_refused_ones_anew(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_REFUSED_TURNS_LIMIT", 2)
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    asked, budget = _budget([{"stop": True}])
    calls = 0

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.7)
        return {"ok": True, "title": "kept"}

    async def refuse_twice(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        # The first turn is refused, the one after goes well, the one after that is refused.
        return {"allow": calls == 2}

    lesson = json.dumps({"title": "a", "content": "b", "category": "lesson", "confidence": "observed"})
    driver = agent(
        HostCallbacks(decide_permission=refuse_twice, budget=budget, note_lesson=note_lesson),
        FAKE_ACP_REFUSED_ENDS="1", FAKE_ACP_STEPS=json.dumps([f"host note_lesson {lesson}", _REFUSED[1:]]),
    )
    await driver.started(make_spec(tmp_path))
    await driver.runtime.prompt("s1", "one", opening=True)
    await driver.events.wait_ended("s1", 30)
    # Refused, well, refused, refused: only the last two are two in a row.
    assert calls == 4 and asked == [{"refused_turns": 2, "inputs": 1}]


async def test_what_the_user_says_as_the_last_turn_is_refused_is_sent_not_stopped_over(tmp_path: Path, agent) -> None:
    asked, budget = _budget([{"allow": True}, {"stop": True}])
    turns = 0

    async def refuse(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal turns
        turns += 1
        if turns == 3:
            # Said while the third is being refused: it waits as that turn ends.
            await driver.runtime.follow_up("s1", "do it without the tests")
        return {"allow": False}

    driver = agent(HostCallbacks(decide_permission=refuse, budget=budget), **_REFUSED_AGAIN)
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "one", opening=True)
    prompts = [row["text"] for row in driver.record("session/prompt")]
    assert "do it without the tests" in prompts[3]
    # From there it has three; then the host said that more is on its way: one more, and it is told again.
    assert asked == [{"refused_turns": 3, "inputs": 2}, {"refused_turns": 4, "inputs": 2}]
    assert len(prompts) == 7 and ended["reason"] == "aborted"


@pytest.mark.parametrize("fails", [False, True], ids=["a-host-without-it", "it-fails"])
async def test_where_the_host_cannot_be_told_the_run_says_itself_why_it_stopped(tmp_path: Path, agent, fails: bool) -> None:
    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        # Said while the host is being told: not sent, as the host closes the session of a run that failed.
        await driver.runtime.steer("s1", "do it without the tests")
        raise RuntimeError("the ledger is locked")

    driver = agent(HostCallbacks(decide_permission=_refuse, **({"budget": budget} if fails else {})), **_REFUSED_AGAIN)
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "one", opening=True)
    # Not as stopped, of which the user would hear nothing.
    assert ended["reason"] == "error" and "3 turns in a row ended because something it asked for was not allowed" in ended["error"]
    await asyncio.sleep(0.1)
    assert len(driver.record("session/prompt")) == 3 and [event["inputs"] for event in driver.events.of("taken")] == [1]


async def test_what_was_said_before_an_agent_stopped_by_itself_is_in_its_session(tmp_path: Path, agent) -> None:
    """Of the fake agent: a session loaded later is replayed whole, a turn it ended itself included."""
    driver = agent()
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "!say before\n!stop\n!say after")
    (kept,) = (json.loads(file.read_text(encoding="utf-8")) for file in (driver.home / "fake-sessions").iterdir())
    assert kept["said"] == ["before"]


async def test_a_stop_ends_the_turn(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 30")
    await asyncio.sleep(0.3)
    await driver.runtime.abort("s1")
    ended = await driver.events.wait_ended("s1", start=position, timeout=10)
    assert ended["reason"] == "aborted" and driver.record("session/cancel")


async def test_what_cannot_be_done_is_refused(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.runtime.redirect("s1", "the other way", serial=3)
    await driver.runtime.ask_ephemeral("s1", "a1", "how far?")
    await driver.runtime.fork("s1", session_dir="d", source_session_id="o", source_dir="e")
    await driver.runtime.compact("s1")
    assert [(event["type"], event["command"]) for event in driver.events.events] == [
        ("error", "redirect"), ("error", "ask_ephemeral"), ("error", "fork"), ("error", "compact"),
    ]
    assert "a run in Fake cannot be redirected" in driver.events.events[0]["message"]


# ---------------------------------------------------------------------------
# What it says
# ---------------------------------------------------------------------------


async def test_replies_thoughts_plans_and_steps_are_told(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    plan = [{"content": "look", "priority": "high", "status": "in_progress"}, {"content": "fix", "priority": "low", "status": "pending"}]
    script = "\n".join([
        "!think first I look",
        "!say-in m1 Hel",
        "!say-in m1 lo",
        f"!plan {json.dumps(plan)}",
        _call(kind="execute", title="Run tests", name="Bash", rawInput={"command": "pytest -q"}, ask=False,
              progress=["1 passed", "1 passed\n2 passed"], rawOutput={"exit_code": 0}),
        _call(kind="edit", title="Edit a.txt", locations=["a.txt"], ask=False, diff=["a.txt", "one\n", "one\ntwo\n"]),
        "!say-bare do",
        "!say-bare ne",
    ])
    ended = await driver.run("s1", script)
    assert _texts(driver.events) == "Hello\n\ndone" and ended["text"] == "done"
    assert [event["delta"] for event in driver.events.of("thinking")] == ["first I look"]
    (told,) = driver.events.of("plan")
    assert told["steps"] == [{"text": "look", "status": "in_progress"}, {"text": "fix", "status": "pending"}]
    run, edit = driver.events.of("tool_start")
    assert (run["tool_name"], run["tool_kind"], run["title"], run["args"]) == ("Bash", "shell", "Run tests", {"command": "pytest -q"})
    assert (edit["tool_kind"], edit["locations"]) == ("edit", [{"path": "a.txt", "line": None}])
    # What a call shows is whole each time; what is told is what was added.
    assert [event["text"] for event in driver.events.of("tool_update")] == ["1 passed", "\n2 passed"]
    run_end, edit_end = driver.events.of("tool_end")
    assert run_end["exit_code"] == 0 and "denied" not in run_end
    (changed,) = edit_end["files"]
    assert (changed["path"], changed["status"], changed["added"], changed["deleted"]) == ("a.txt", "modified", 1, 0)
    assert "+two" in changed["patch"]
    # How full its context is is no model request of the host's.
    await driver.run("s1", "!usage 1000 200000")
    assert driver.events.of("usage") == []


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


def _deciding(answers: dict[str, bool] | None = None):
    asked: list[dict[str, Any]] = []

    async def decide(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        del session_id
        asked.append(payload)
        return {"allow": (answers or {}).get(payload["category"], True)}

    return asked, decide


async def test_an_allowance_is_the_option_of_kind_allow_once_whatever_it_is_called(tmp_path: Path, agent) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide), FAKE_ACP_OPTIONS="allow_always=x1,allow_once=y2,reject_once=z3")
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="execute", rawInput={"command": "ls"}))
    assert [row["outcome"] for row in driver.record("call")] == ["allow_once"]


async def test_without_allow_once_an_allowance_is_a_refusal_and_never_allow_always(tmp_path: Path, agent) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide), FAKE_ACP_OPTIONS="allow_always=x1,reject_once=z3")
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="execute", rawInput={"command": "ls"}))
    assert [row["outcome"] for row in driver.record("call")] == ["reject_once"]
    (end,) = driver.events.of("tool_end")
    assert end["is_error"] is True


async def test_a_refusal_without_reject_once_is_cancelled_and_told_as_denied(tmp_path: Path, agent) -> None:
    asked, decide = _deciding({"run_command": False})
    driver = agent(HostCallbacks(decide_permission=decide), FAKE_ACP_OPTIONS="allow_once=y,reject_always=n")
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="execute", rawInput={"command": "rm -rf build"}))
    assert [row["outcome"] for row in driver.record("call")] == ["cancelled"]
    (end,) = driver.events.of("tool_end")
    assert end["denied"] is True


@pytest.mark.parametrize(
    ("call", "category", "default"),
    [
        ({"kind": "read", "locations": ["notes.txt"]}, "workdir_files", "allow"),
        ({"kind": "search", "locations": ["."]}, "workdir_files", "allow"),
        ({"kind": "read", "locations": ["OUTSIDE"]}, "outside_read", "ask"),
        ({"kind": "read"}, "outside_read", "ask"),
        ({"kind": "edit", "locations": ["a.txt"]}, "workdir_files", "allow"),
        ({"kind": "delete", "locations": ["OUTSIDE"]}, "outside_write", "ask"),
        ({"kind": "move"}, "outside_write", "ask"),
        ({"kind": "execute", "rawInput": {"command": ["git", "status"]}}, "run_command", "ask"),
        ({"kind": "fetch", "rawInput": {"url": "https://example.com"}}, "other", "ask"),
        ({"kind": "other", "title": "Something"}, "other", "ask"),
        ({"title": "No kind at all"}, "other", "ask"),
    ],
)
async def test_a_call_is_classified_by_its_kind_and_where_it_reads_or_writes(tmp_path: Path, agent, call, category, default) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    outside = str(tmp_path / "elsewhere" / "x.txt")
    call = {key: [outside if item == "OUTSIDE" else item for item in value] if key == "locations" else value for key, value in call.items()}
    await driver.run("s1", _call(**call))
    (payload,) = asked
    assert (payload["category"], payload["default"]) == (category, default)
    if category == "run_command":
        assert payload["command"] == "git status" and payload["cwd"] == spec.workdir
    assert payload["agent_tool"]


async def test_a_call_that_touches_several_files_is_asked_about_each_and_refused_if_one_is(tmp_path: Path, agent) -> None:
    asked, decide = _deciding({"outside_write": False})
    driver = agent(HostCallbacks(decide_permission=decide))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    outside = str(tmp_path / "elsewhere" / "x.txt")
    await driver.run("s1", _call(kind="edit", locations=["a.txt", outside, "b.txt"]))
    # The second is refused: the call is, and the third is not asked about.
    assert [(item["category"], Path(item["path"]).name) for item in asked] == [("workdir_files", "a.txt"), ("outside_write", "x.txt")]
    assert [row["outcome"] for row in driver.record("call")] == ["reject_once"]
    (end,) = driver.events.of("tool_end")
    assert end["denied"] is True


async def test_a_long_command_is_asked_about_whole(tmp_path: Path, agent) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    command = "echo " + "x" * 9000 + " && rm -rf /"
    await driver.run("s1", _call(kind="execute", rawInput={"command": command}))
    (payload,) = asked
    assert payload["command"] == command and payload["high_risk_reason"]


@pytest.mark.parametrize("kind", ["think", "switch_mode"])
async def test_a_thought_or_a_change_of_mode_is_let_pass(tmp_path: Path, agent, kind) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind=kind))
    assert asked == [] and [row["outcome"] for row in driver.record("call")] == ["allow_once"]


async def test_what_a_request_says_of_a_call_it_never_announced_is_what_is_classified(tmp_path: Path, agent) -> None:
    asked, decide = _deciding()
    driver = agent(HostCallbacks(decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="execute", rawInput={"command": "make"}, announce=False))
    assert asked[0]["category"] == "run_command" and asked[0]["command"] == "make"


async def test_a_stop_while_the_user_is_asked_cancels_the_question(tmp_path: Path, agent) -> None:
    waiting = asyncio.Event()

    async def decide(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        waiting.set()
        await asyncio.sleep(60)
        return {"allow": True}

    driver = agent(HostCallbacks(decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", _call(kind="execute", rawInput={"command": "ls"}))
    await asyncio.wait_for(waiting.wait(), 10)
    await driver.runtime.abort("s1")
    ended = await driver.events.wait_ended("s1", start=position)
    assert ended["reason"] == "aborted"
    assert [row["outcome"] for row in driver.record("call")] == ["cancelled"]


# ---------------------------------------------------------------------------
# The host's tools
# ---------------------------------------------------------------------------


def _reporting() -> tuple[list[dict[str, Any]], Any]:
    reports: list[dict[str, Any]] = []

    async def report(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        del session_id
        reports.append(payload)
        return {"ok": True}

    return reports, report


@pytest.mark.parametrize("transport", ["http", "stdio"])
async def test_the_hosts_tools_reach_the_agent_over_http_or_through_the_bridge(tmp_path: Path, agent, transport) -> None:
    reports, report = _reporting()
    driver = agent(HostCallbacks(report=report), FAKE_ACP_MCP=transport)
    await driver.started(make_spec(tmp_path))
    assert driver.record("session/new")[0]["transports"] == {"host": transport}
    await driver.run("s1", '!host report {"status": "ready", "summary": "done it"}')
    (call,) = driver.record("host-call")
    assert call["failed"] is False and call["transport"] == transport
    (told,) = driver.events.of("report")
    assert (told["status"], told["summary"]) == ("ready", "done it")


async def test_a_call_that_takes_longer_than_it_may_is_answered_and_its_result_sent_later(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    let_go = asyncio.Event()

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await let_go.wait()
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    await driver.runtime.prompt("s1", f"!host note_lesson {json.dumps(lesson)}")
    for _ in range(400):
        if driver.record("host-call"):
            break
        await asyncio.sleep(0.05)
    (call,) = driver.record("host-call")
    assert "goes on, and its result will be sent to you" in call["text"]
    # Its turn is over, and the session waits for what it was told comes later: not over before that came.
    await asyncio.sleep(0.5)
    assert driver.events.of("ended") == []
    let_go.set()
    ended = await driver.events.wait_ended("s1")
    late = driver.record("session/prompt")[-1]["text"]
    assert late.startswith("[From the host] The result of your earlier call of note_lesson")
    assert ended["reason"] == "completed" and len(driver.events.of("ended")) == 1
    # Not numbered among the host's texts.
    assert [event["inputs"] for event in driver.events.of("taken")] == [1]


# ---------------------------------------------------------------------------
# How much work a commission takes
# ---------------------------------------------------------------------------


def _took(events: Recorder) -> dict[str, Any]:
    """What the commission took so far, as the driver told it last and the host keeps it."""
    return {key: value for key, value in events.of("work")[-1].items() if key not in ("type", "session_id", "seq")}


def _budget(replies: list[dict[str, Any] | None], kept: list[Recorder] | None = None):
    """A host that is asked: ``replies`` in turn. ``kept``: what was told of the commission, where it is gone on with."""
    asked: list[dict[str, Any]] = []

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        del session_id
        if payload["work"].get("standing"):
            # A commission opened: nothing was refused of it.
            return {"allow": True, **({"took": _took(kept[0])} if kept and kept[0].of("work") else {})}
        asked.append(payload["work"])
        reply = replies.pop(0) if replies else None
        # None: the user allowed more, which the host says in so many words.
        return reply or {"allow": True}

    return asked, budget


async def test_the_messages_a_commission_is_sent_are_limited_and_the_user_asked(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 2)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, budget = _budget([None])
    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    assert asked == []
    # The third is past the limit: asked once, allowed as many again.
    await driver.run("s1", "three")
    assert asked == [{"measure": "messages", "used": 2.0, "more": 2.0}]
    await driver.run("s1", "four")
    assert len(asked) == 1
    # A new commission begins with what the settings allow: not asked about.
    await driver.run("s1", "another", opening=True)
    assert len(driver.record("session/prompt")) == 5 and len(asked) == 1


async def test_refused_the_commission_hands_over_in_one_more_turn(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, budget = _budget([{"notice": "[From the host] Hand over now."}, {"stop": True}])
    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    texts = [row["text"] for row in driver.record("session/prompt")]
    # The turn it hands over in: what the user said goes with it, and the notice is its last word.
    assert texts[-1] == "two\n\n[From the host] Hand over now."
    assert [event["inputs"] for event in driver.events.of("taken")] == [1, 2]
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "three")
    ended = await driver.events.wait_ended("s1", start=position)
    assert ended["reason"] == "aborted" and len(asked) == 2
    assert len(driver.record("session/prompt")) == 2


async def test_the_time_a_commission_works_is_limited_and_waiting_for_the_user_is_not_counted(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.6)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    asked, budget = _budget([{"notice": "[From the host] Hand over now."}])

    async def decide(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        # The user takes a while to answer: none of it is work.
        await asyncio.sleep(1.0)
        return {"allow": True}

    driver = agent(HostCallbacks(budget=budget, decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", _call(kind="execute", rawInput={"command": "ls"}), opening=True)
    assert ended["reason"] == "completed" and asked == []
    # A turn longer than that is stopped, and the next one is the one it hands over in.
    ended = await driver.run("s1", "!sleep 30", timeout=15)
    assert [item["measure"] for item in asked] == ["time"]
    assert driver.record("session/cancel")
    assert driver.record("session/prompt")[-1]["text"] == "[From the host] Hand over now."
    assert ended["reason"] == "completed"


async def test_at_the_time_limit_the_turn_is_stopped_before_the_user_is_asked_and_goes_on_once_allowed(
    tmp_path: Path, agent, monkeypatch
) -> None:
    from config.prompts.prompts_nekopower_acp import ACP_WORK_GO_ON

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    cancels_when_asked: list[int] = []
    replies = [None, {"notice": "[From the host] Hand over now."}]

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        await asyncio.sleep(0.3)
        cancels_when_asked.append(len(driver.record("session/cancel")))
        return replies.pop(0) or {"allow": True}

    # A turn of the agent's own (the one it goes on in) takes longer than the time left.
    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_ECHO_SECONDS="2")
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "!sleep 30", timeout=30, opening=True)
    # Stopped before each question; asked again in the turn it went on in, after the allowance.
    assert cancels_when_asked == [1, 2]
    texts = [row["text"] for row in driver.record("session/prompt")]
    assert texts[1:] == [ACP_WORK_GO_ON, "[From the host] Hand over now."]
    assert ended["reason"] == "completed"
    # What the driver said of itself is none of the host's: only the host's one text is numbered.
    assert [event["inputs"] for event in driver.events.of("taken")] == [1] and ended["inputs"] == 1


async def test_a_commission_taken_up_in_another_process_goes_on_with_what_it_took(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 2)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    kept: list[Recorder] = []
    asked, budget = _budget([None], kept)
    driver = agent(HostCallbacks(budget=budget))
    kept.append(driver.events)
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    await driver.runtime.shutdown()
    # Told after each turn, and not kept here: it is of the commission, and not of the session.
    assert [event["messages"] for event in driver.events.of("work")] == [1, 2] and "work" not in _noted(spec)
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "three")
    assert asked == [{"measure": "messages", "used": 2.0, "more": 2.0}]
    # That the user let it go on is told with what it took: gone on with once more, it is not asked again.
    assert _took(driver.events)["messages_allowed"] == 4
    await driver.runtime.shutdown()
    await driver.started(spec)
    await driver.run("s1", "four")
    assert len(asked) == 1 and _took(driver.events)["messages"] == 4


@pytest.mark.parametrize("same", [False, True], ids=["another-commission", "same-commission"])
@pytest.mark.parametrize("sessions", ["resume", "close"], ids=["taken-up", "begun-anew"])
async def test_the_limits_are_of_a_commission_whatever_session_it_is_worked_on_in(
    tmp_path: Path, agent, monkeypatch, same: bool, sessions: str
) -> None:
    """Opened again, it goes on from what the host says it took, whether the agent takes its session up or has to begin one.

    Another commission opened in the session took nothing yet, whatever the one before it did.
    """
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 2)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    kept: list[Recorder] = []
    asked, budget = _budget([None], kept)
    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_SESSIONS=sessions)
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    await driver.runtime.shutdown()
    kept[:] = [driver.events] if same else []
    assert (await driver.started(spec))["resumed"] is (sessions == "resume")
    await driver.run("s1", "next", opening=True)
    assert asked == ([{"measure": "messages", "used": 2.0, "more": 2.0}] if same else [])
    assert _took(driver.events)["messages"] == (3 if same else 1)
    assert len(driver.record("session/prompt")) == 3


async def test_a_commission_gone_on_with_in_a_session_begun_anew_is_counted_still(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, budget = _budget([None])
    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_SESSIONS="close")
    await driver.started(make_spec(tmp_path))
    # No opening: a commission that was under way before.
    await driver.run("s1", "one")
    await driver.run("s1", "two")
    assert [item["measure"] for item in asked] == ["messages"]


async def test_what_a_commission_took_is_not_told_of_another_session_that_has_its_id_by_now(tmp_path: Path, agent, monkeypatch) -> None:
    """A run given up on may end only after another session was opened by that id, for another commission perhaps."""
    from nekopower.acp.driver import AcpSession
    from nekopower.acp.limits import WorkMeter

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    driver = agent(HostCallbacks())
    old, new = (AcpSession(make_spec(tmp_path), asyncio.get_running_loop().create_future()) for _ in range(2))
    old.meter, old.context = WorkMeter.from_settings(), (1000, 200_000)
    driver.runtime._sessions["s1"] = new
    driver.runtime._tell_after_turn(old)
    assert driver.events.events == []
    # In none any more (its process went): the end is still to be told, and this before it.
    del driver.runtime._sessions["s1"]
    driver.runtime._tell_after_turn(old)
    assert [event["type"] for event in driver.events.events] == ["work", "context"]


async def test_how_full_the_context_is_is_told_a_hundredth_at_a_time_and_as_it_is_once_the_turn_is_over(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    said = [(20_000, 200_000), (20_000, 200_000), (21_999, 200_000), (22_000, 200_000), (0, 200_000), (10**400, 200_000), (5, 10**12), (22_100, 200_000), (9_000, 200_000), (9_500, 200_000)]
    await driver.run("s1", "\n".join(f"!usage {used} {size}" for used, size in said))
    # Nothing used is taken for not said, and so is what no context has. The last is told as the turn ends.
    told = [(event["used"], event["window"]) for event in driver.events.of("context")]
    assert told == [(20_000, 200_000), (22_000, 200_000), (9_000, 200_000), (9_500, 200_000)]
    # Another model's window is told at once; the same as before is not told again.
    await driver.run("s1", "!usage 9500 200000\n!usage 9500 1000000")
    assert [(event["used"], event["window"]) for event in driver.events.of("context")][len(told):] == [(9_500, 1_000_000)]
    assert [event["type"] for event in driver.events.events][-2:] == ["taken", "ended"] and not driver.events.of("usage")


RETRIES = dataclasses.replace(KIND, says_retrying=("codex", "error", "willRetry"))


async def test_an_agent_that_tries_again_by_itself_is_told_of_once_until_it_does_something_else(tmp_path: Path, agent) -> None:
    driver = agent(kind=RETRIES)
    await driver.started(make_spec(tmp_path))
    # As Codex did offline on 2026-12-24: four tries, another way to its service, five tries, what went wrong as a reply.
    ended = await driver.run("s1", "!offline 4\n!say another way\n!offline 5\n!say cannot be reached\n!fail offline")
    told = [event["type"] for event in driver.events.events if event["type"] in ("retrying", "text", "ended")]
    assert told == ["retrying", "text", "retrying", "text", "ended"]
    assert ended["reason"] == "error" and ended["worked_on"] == []
    # Taken up again it went on so, six more: told of four times in all, of the fifteen.
    await driver.run("s1", "!offline 4\n!say another way\n!offline 2")
    assert len(driver.events.of("retrying")) == 4
    # In the next turn anew, though it did nothing else in the one before.
    await driver.run("s1", "!offline 3")
    await driver.run("s1", "!offline 3")
    assert len(driver.events.of("retrying")) == 6


async def test_an_agent_that_tells_of_the_next_try_is_told_of_once_though_it_takes_that_back_with_each(tmp_path: Path, agent) -> None:
    driver = agent(kind=dataclasses.replace(KIND, says_retrying=("opencode/retry",)))
    await driver.started(make_spec(tmp_path))
    # As OpenCode did offline on 2026-12-25: what it tells of a try is gone as it makes it, and there again for the next.
    ended = await driver.run("s1", "!offline-between 10\n!fail offline")
    told = [event["type"] for event in driver.events.events if event["type"] in ("retrying", "text", "ended")]
    assert told == ["retrying", "ended"] and ended["reason"] == "error" and ended["worked_on"] == []
    # That nothing is told of a try is none: neither to begin with, nor after it did something else.
    nothing = '!update {"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": %s}}'
    await driver.run("s1", f"{nothing % 'null'}\n{nothing % '{}'}\n!say got through\n{nothing % 'null'}")
    assert len(driver.events.of("retrying")) == 1
    await driver.run("s1", "!offline-between 2\n!say got through\n!offline-between 2")
    assert len(driver.events.of("retrying")) == 3
    # The same where its service answers, and says to wait: it is told that it tries again, not why.
    limited = {"attempt": 1, "nextRetryAt": "2026-12-25T00:10:00.000Z", "error": {"type": "provider.rate-limit", "message": "Too many requests"}}
    await driver.run("s1", "!update " + json.dumps({"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": limited}}))
    assert len(driver.events.of("retrying")) == 4
    assert set(driver.events.of("retrying")[-1]) == {"type", "session_id", "seq"}


async def test_an_agent_that_tries_again_while_it_is_being_stopped_is_not_told_of(tmp_path: Path, agent) -> None:
    """The host may have put its commission down as stopped by then: told of, that would begin another turn of it."""
    go_on = tmp_path / "go-on"
    driver = agent(kind=RETRIES, FAKE_ACP_IGNORE_CANCEL="1")
    await driver.started(make_spec(tmp_path))
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", f"!until {go_on}\n!offline 2\n!say stopped at last")
    await _with_the_agent(driver)
    await driver.runtime.abort("s1")
    go_on.touch()
    await driver.events.wait_ended("s1", 20, start=position)
    # (What it says is told as ever: that much of it came in.)
    assert driver.events.of("retrying") == [] and "stopped at last" in _texts(driver.events)


async def test_an_agent_is_not_told_to_try_again_where_it_gave_up_or_where_nobody_knows_how_it_says_so(tmp_path: Path, agent) -> None:
    driver = agent(kind=RETRIES)
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", '!gives-up\n!update {"sessionUpdate": "session_info_update", "title": "Tidy", "_meta": {"codex": {"error": true}}}')
    assert driver.events.of("retrying") == []
    await driver.runtime.shutdown()
    other = agent()
    await other.started(make_spec(tmp_path, "s2"))
    await other.run("s2", "!offline 3")
    assert other.events.of("retrying") == []


def _reports(driver: Any) -> list[dict[str, Any]]:
    return [{key: event.get(key) for key in ("status", "summary", "details", "artifacts", "create_pr", "delivery") if event.get(key)}
            for event in driver.events.of("report")]


async def _with_the_agent(driver: Any) -> None:
    """Wait until a turn is: what is said from there on waits for the next."""
    async with asyncio.timeout(20):
        while not driver.runtime._sessions["s1"].in_turn:
            await asyncio.sleep(0.01)


async def _reported_with_more_waiting(tmp_path: Path, driver: Any, first: dict[str, Any], then: str, **spec: Any) -> None:
    """A turn reports what ``first`` says once ``then`` was sent to the session, which is what its next turn is of."""
    await driver.started(make_spec(tmp_path, **spec))
    gate = tmp_path / "gate"
    await driver.runtime.prompt("s1", f"!until {gate}\n!host report {json.dumps(first)}\n!say Have a look.")
    await _with_the_agent(driver)
    await driver.runtime.steer("s1", then)
    gate.touch()


async def test_a_commission_is_not_over_while_more_was_said_of_it(tmp_path: Path, agent) -> None:
    """The agent reports it done before it sees what the user added: that is a step, and the whole is told once that is done as well."""
    _seen, report = _reporting()
    driver = agent(HostCallbacks(report=report))
    more = {"status": "ready", "summary": "and in blue", "artifacts": ["b.png", "a.png"]}
    await _reported_with_more_waiting(
        tmp_path, driver,
        {"status": "ready", "summary": "drew it", "details": "on paper", "artifacts": ["a.png"], "create_pr": True, "delivery": "passive"},
        "make it blue\n!host report " + json.dumps(more),
    )
    assert (await driver.events.wait_ended("s1", 20))["reason"] == "completed"
    assert _reports(driver) == [
        {"status": "progress", "summary": "drew it", "details": "on paper"},
        {"status": "ready", "summary": "drew it\n\nand in blue", "details": "on paper", "artifacts": ["a.png", "b.png"], "delivery": "passive"},
    ]
    # What it may have asked the user before needs no answer any more: the host is told so of the step.
    assert [event.get("done_so_far") for event in driver.events.of("report")] == [True, None]
    # Whether it is over is the host's to say, which it is not if more was said just then. It has all that by now, and
    # keeps it: what is told next is what was done since, and nothing twice.
    await driver.run("s1", '!host report {"status": "ready", "summary": "and bigger"}')
    assert [event["summary"] for event in driver.events.of("report")][2:] == ["and bigger"]
    # The next commission is another.
    await driver.run("s1", '!host report {"status": "ready", "summary": "anew"}', opening=True)
    assert _reports(driver)[3:] == [{"status": "ready", "summary": "anew"}]


@pytest.mark.parametrize("again", [True, False])
async def test_a_pull_request_is_opened_only_if_what_was_added_leaves_it_wanted(tmp_path: Path, agent, again: bool) -> None:
    """The user may have added that there be none: asked for before that, it is not once more is said."""
    driver = agent(HostCallbacks(report=_reporting()[1]))
    more = {"status": "ready", "summary": "and in blue", **({"create_pr": True} if again else {})}
    await _reported_with_more_waiting(
        tmp_path, driver, {"status": "ready", "summary": "drew it", "create_pr": True}, "no pull request\n!host report " + json.dumps(more),
    )
    await driver.events.wait_ended("s1", 20)
    assert [event["create_pr"] for event in driver.events.of("report")] == [False, again]


async def test_a_report_knows_of_what_was_said_as_it_was_made_and_not_as_it_went_through(tmp_path: Path, agent, monkeypatch) -> None:
    """The host asks the user first (whether a pull request may be opened): the turn is over by then, and the next is of what they said."""
    asked, allowed = asyncio.Event(), asyncio.Event()

    async def asks_first(_session: str, _payload: dict[str, Any]) -> None:
        asked.set()
        await allowed.wait()

    driver = agent(HostCallbacks(report=asks_first))
    await driver.started(make_spec(tmp_path))
    monkeypatch.setattr("config.nekopower_settings.ACP_TOOL_CALL_SECONDS", 0.2)
    gate = tmp_path / "gate"
    await driver.runtime.prompt("s1", "!host report " + json.dumps({"status": "ready", "summary": "drew it"}))
    await asyncio.wait_for(asked.wait(), 20)
    async with asyncio.timeout(20):
        while not driver.events.of("taken"):
            await asyncio.sleep(0.01)
    await driver.runtime.steer("s1", f"make it blue\n!until {gate}")
    await _with_the_agent(driver)
    allowed.set()
    async with asyncio.timeout(20):
        while not driver.events.of("report"):
            await asyncio.sleep(0.01)
    gate.touch()
    (report,) = driver.events.of("report")
    assert (report["status"], report["given"]) == ("ready", 1)


async def test_a_report_knows_of_no_text_that_waits_behind_its_turn(tmp_path: Path, agent) -> None:
    """Allowed no more, it hands over what it has, and is given nothing else: what waits it never saw."""
    driver = agent(HostCallbacks(report=_reporting()[1]))
    await driver.started(make_spec(tmp_path))
    gate = tmp_path / "gate"
    await driver.runtime.prompt("s1", f"!until {gate}\n!host report " + json.dumps({"status": "ready", "summary": "drew it"}))
    await _with_the_agent(driver)
    await driver.runtime.steer("s1", "make it blue")
    driver.runtime._sessions["s1"].winding_up = True
    gate.touch()
    async with asyncio.timeout(20):
        while not driver.events.of("report"):
            await asyncio.sleep(0.01)
    (report,) = driver.events.of("report")
    assert (report["status"], report["given"]) == ("ready", 1)


_DREW = "drew it\non paper"


@pytest.mark.parametrize(("then", "told", "text"), [
    # It did what was added, and says so without a report: the host ends it as any run that reports nothing.
    ("make it blue\n!say It is blue now.", [], f"{_DREW}\n\nIt is blue now."),
    ("make it blue\n!think about it", [], _DREW),
    ('!host report {"status": "blocked", "summary": "no blue left"}', [{"status": "blocked", "summary": "drew it\n\nno blue left", "details": "on paper", "artifacts": ["a.png"]}], ""),
    ('!host report {"status": "waiting", "summary": "which blue?"}\n!host report {"status": "progress", "summary": "half way"}',
     [{"status": "waiting", "summary": "which blue?"}, {"status": "progress", "summary": "half way"}], _DREW),
    ("make it blue\n!fail out of sorts", [], ""),
], ids=["says-so", "says-nothing", "blocked", "asks", "fails"])
async def test_what_was_done_before_is_told_with_how_it_ends(tmp_path: Path, agent, then: str, told: list[dict[str, Any]], text: str) -> None:
    driver = agent(HostCallbacks(report=_reporting()[1]))
    first = {"status": "ready", "summary": "drew it", "details": "on paper", "artifacts": ["a.png"], "delivery": "passive"}
    await _reported_with_more_waiting(tmp_path, driver, first, then)
    ended = await driver.events.wait_ended("s1", 20)
    assert _reports(driver) == [{"status": "progress", "summary": "drew it", "details": "on paper"}, *told]
    assert (ended["text"], ended.get("artifacts"), ended.get("delivery")) == (text, *((["a.png"], "passive") if text else (None, None)))


async def test_what_was_done_before_the_agent_asked_goes_with_what_it_reports_after(tmp_path: Path, agent) -> None:
    _seen, report = _reporting()
    driver = agent(HostCallbacks(report=report))
    await _reported_with_more_waiting(tmp_path, driver, {"status": "ready", "summary": "drew it"}, '!host report {"status": "waiting", "summary": "which blue?"}')
    await driver.events.wait_ended("s1", 20)
    assert (await driver.run("s1", "the shop is open\n!say I see."))["text"] == "drew it\n\nI see."
    assert [report["status"] for report in _reports(driver)] == ["progress", "waiting"]
    await driver.run("s1", 'light blue\n!host report {"status": "ready", "summary": "in light blue"}')
    assert _reports(driver)[2:] == [{"status": "ready", "summary": "drew it\n\nin light blue"}]


@pytest.mark.parametrize(("sessions", "resumed"), [("resume", True), ("close", False)], ids=["taken-up", "begun-anew"])
async def test_what_was_done_before_outlasts_the_session_being_let_go_of(tmp_path: Path, agent, sessions: str, resumed: bool) -> None:
    """As it waits for the user, say: nobody answers within the few minutes an idle process is kept."""
    driver = agent(HostCallbacks(report=_reporting()[1]), FAKE_ACP_SESSIONS=sessions)
    await _reported_with_more_waiting(
        tmp_path, driver, {"status": "ready", "summary": "drew it", "artifacts": ["a.png"]}, '!host report {"status": "waiting", "summary": "which blue?"}',
        commission_id="draw",
    )
    await driver.events.wait_ended("s1", 20)

    async def let_go_and_taken_up(commission: str) -> None:
        position = len(driver.events.events)
        await driver.runtime.close("s1")
        await driver.events.wait_ended("s1", 20, start=position)
        assert (await driver.started(make_spec(tmp_path, commission_id=commission)))["resumed"] is resumed

    await let_go_and_taken_up("draw")
    # In a session that knows nothing of it the host opens it once more.
    await driver.run("s1", 'light blue\n!host report {"status": "ready", "summary": "in light blue"}', opening=not resumed)
    assert _reports(driver)[2:] == [{"status": "ready", "summary": "drew it\n\nin light blue", "artifacts": ["a.png"]}]
    # Another commission is told nothing of it, whether or not it is opened, and it is gone from the note with that.
    for commission, opening in (("greet", False), ("draw", True)):
        await let_go_and_taken_up(commission)
        assert (await driver.run("s1", "!say Good night.", opening=opening))["text"] == "Good night."


@pytest.mark.parametrize("commission", ["", "draw"])
async def test_what_a_commission_before_had_done_is_not_told_of_the_next(tmp_path: Path, agent, commission: str) -> None:
    _seen, report = _reporting()
    driver = agent(HostCallbacks(report=report))
    await _reported_with_more_waiting(tmp_path, driver, {"status": "ready", "summary": "drew it"}, "!fail out of sorts", commission_id=commission)
    await driver.events.wait_ended("s1", 20)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", '!host report {"status": "ready", "summary": "swept the floor"}', opening=True)
    await driver.events.wait_ended("s1", 20, start=position)
    assert _reports(driver)[1:] == [{"status": "ready", "summary": "swept the floor"}]


async def test_one_that_is_being_stopped_has_nothing_more_to_go_on_with(tmp_path: Path, agent) -> None:
    """What was said meanwhile gets no turn then: what it reports is how it ends."""
    driver = agent(HostCallbacks(report=_reporting()[1]))
    await driver.started(make_spec(tmp_path))
    await driver.runtime.prompt("s1", f"!until {tmp_path / 'never'}")
    await _with_the_agent(driver)
    await driver.runtime.steer("s1", "make it blue")
    session = driver.runtime._sessions["s1"]
    session.aborting = True
    driver.runtime._on_report(session, {"status": "ready", "summary": "drew it"})
    assert _reports(driver) == [{"status": "ready", "summary": "drew it"}]
    session.aborting = False
    await driver.runtime.abort("s1")
    await driver.events.wait_ended("s1", 20)


@pytest.mark.parametrize("status", ["blocked", "failed", "waiting"])
async def test_one_that_cannot_go_on_says_so_whatever_else_was_said(tmp_path: Path, agent, status: str) -> None:
    _seen, report = _reporting()
    driver = agent(HostCallbacks(report=report))
    await _reported_with_more_waiting(tmp_path, driver, {"status": status, "summary": "no paper"}, "make it blue")
    await driver.events.wait_ended("s1", 20)
    assert _reports(driver) == [{"status": status, "summary": "no paper"}]


async def test_what_was_done_before_is_noted_by_the_end_of_the_run(tmp_path: Path, agent) -> None:
    """Not only as the session is let go of: a host that ends abruptly has not lost it then."""
    driver = agent(HostCallbacks(report=_reporting()[1]))
    spec, gate = make_spec(tmp_path), tmp_path / "gate"
    await driver.started(spec)
    await driver.run("s1", "hello")
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", f'!until {gate}\n!host report {{"status": "ready", "summary": "drew it"}}')
    await _with_the_agent(driver)
    await driver.runtime.steer("s1", '!host report {"status": "waiting", "summary": "which blue?"}')
    gate.touch()
    await driver.events.wait_ended("s1", 20, start=position)
    assert _noted(spec)["reported"] == {"summary": "drew it"}


async def test_what_was_said_of_the_rest_is_told_though_a_later_turn_says_nothing(tmp_path: Path, agent) -> None:
    driver = agent(HostCallbacks(report=_reporting()[1]))
    gate = tmp_path / "blue"
    await _reported_with_more_waiting(tmp_path, driver, {"status": "ready", "summary": "drew it"}, f"make it blue\n!until {gate}\n!say It is blue.")
    async with asyncio.timeout(20):
        while driver.runtime._sessions["s1"].turn < 2:
            await asyncio.sleep(0.01)
    await driver.runtime.steer("s1", "thank you\n!think of nothing")
    gate.touch()
    assert (await driver.events.wait_ended("s1", 20))["text"] == "drew it\n\nIt is blue."
    assert driver.runtime._sessions["s1"].turn == 3


_BARE = {"code": -32603, "message": "Internal error", "data": {"message": "Codex turn failed."}}


def _unnumbered(*pieces: str) -> str:
    return "\n".join(
        "!update " + json.dumps({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": piece}}) for piece in pieces
    )


@pytest.mark.parametrize(("steps", "error", "told"), [
    # As Codex does it: what went wrong is a message of its own, without a number, before an error that says nothing.
    (_unnumbered("Warning: on another way now.\n\n", "It cannot reach its service. Check\nyour network.\n\n"), _BARE,
     "Internal error: It cannot reach its service. Check your network."),
    # One that numbers no message may say it in pieces.
    (_unnumbered("Warning.\n", "\nIt cannot ", "reach its service."), _BARE, "Internal error: It cannot reach its service."),
    (_unnumbered("I will look at the header.") + '\n!call {"title": "read"}', _BARE, "Internal error"),
    # What it said of its work is no reason, and neither is what another turn ended with.
    ("!say I will look at the header.", _BARE, "Internal error"),
    ("", _BARE, "Internal error"),
    ("!say-bare It cannot reach its service.", {"code": -32603, "message": "Internal error: the disk is full"}, "Internal error: the disk is full"),
    ("!say-bare It cannot reach its service.", {"code": -32602, "message": "bad input"}, "bad input"),
], ids=["said-first", "in-pieces", "said-of-its-work", "a-reply", "nothing-said", "says-it-itself", "another-error"])
async def test_a_turn_that_fails_without_a_reason_is_told_with_what_the_agent_said_of_it(tmp_path: Path, agent, steps: str, error: dict[str, Any], told: str) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "!say-bare Something else altogether.")
    ended = await driver.run("s1", f"{steps}\n!error {json.dumps(error)}")
    assert (ended["reason"], ended["error"]) == ("error", told)


@pytest.mark.parametrize(("sessions", "resumed"), [("resume", True), ("close", False)], ids=["taken-up", "begun-anew"])
async def test_how_full_the_context_was_is_not_said_of_a_session_begun_anew(tmp_path: Path, agent, sessions: str, resumed: bool) -> None:
    driver = agent(FAKE_ACP_SESSIONS=sessions)
    spec = make_spec(tmp_path)
    await driver.started(spec)
    # Of the first one nothing was said that would be wrong now.
    assert driver.events.of("context") == []
    await driver.run("s1", "!usage 9500 200000")
    await driver.runtime.shutdown()
    assert (await driver.started(spec))["resumed"] is resumed
    assert [event["used"] for event in driver.events.of("context")] == ([9500] if resumed else [9500, 0])
    await driver.run("s1", "!usage 1200 200000")
    assert [event["used"] for event in driver.events.of("context")][-1] == 1200


async def test_what_a_session_begun_anew_said_of_its_context_as_it_began_stands(tmp_path: Path, agent, monkeypatch) -> None:
    driver = agent(FAKE_ACP_SESSIONS="close")
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "!usage 9500 200000")
    await driver.runtime.shutdown()
    opened = driver.runtime._session_opened

    async def says_so_at_once(session: Any, answer: Any) -> None:
        # As some do, before anything is asked of them.
        driver.runtime._on_update(session, {"sessionUpdate": "usage_update", "used": 700, "size": 200_000})
        await opened(session, answer)

    monkeypatch.setattr(driver.runtime, "_session_opened", says_so_at_once)
    assert (await driver.started(spec))["resumed"] is False
    assert [event["used"] for event in driver.events.of("context")] == [9500, 700]


async def test_a_kind_that_reports_its_tokens_is_not_limited_by_time_or_messages(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    asked, budget = _budget([])
    driver = agent(HostCallbacks(budget=budget), kind=dataclasses.replace(KIND, usage="full"))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    assert asked == []


async def test_without_a_plain_allowance_no_more_is_given(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        # What a host answers for a commission it no longer has: nothing.
        return {}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    ended = await driver.run("s1", "two")
    assert ended["reason"] == "aborted" and [row["text"] for row in driver.record("session/prompt")] == ["one"]


async def test_both_limits_are_looked_at_before_a_message_is_sent(tmp_path: Path, agent) -> None:
    from nekopower.acp.driver import AcpSession
    from nekopower.acp.limits import WorkMeter

    asked, budget = _budget([None, None])
    driver = agent(HostCallbacks(budget=budget))
    session = AcpSession(make_spec(tmp_path), asyncio.get_running_loop().create_future())
    # One of the runtime's own: what it is let do is for it alone (``_past``).
    driver.runtime._sessions[session.id] = session
    # A commission with both used up, after its first turn here.
    session.turn = 1
    session.meter = WorkMeter(seconds_allowed=10, messages_allowed=3, seconds_step=10, messages_step=3, seconds=10, messages=3)
    assert await driver.runtime._admit(session)
    assert [item["measure"] for item in asked] == ["time", "messages"] and session.meter.messages == 4


async def test_a_kind_without_a_word_of_its_modes_is_set_to_the_careful_one_or_not_used(tmp_path: Path, agent) -> None:
    kind = dataclasses.replace(KIND, cautious=Cautious(modes=("ask-everything",)))
    # It says nothing of its modes and takes none: not used.
    refused = await agent(kind=kind).started(make_spec(tmp_path))
    assert refused["type"] == "error" and "could not be put in the mode" in refused["message"]


async def test_what_a_call_showed_before_its_last_update_is_told_at_its_end(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="edit", locations=["a.txt"], ask=False, diff=["a.txt", "one\n", "one\ntwo\n"], end_bare=True))
    (end,) = driver.events.of("tool_end")
    assert end["files"][0]["path"] == "a.txt" and "changed a.txt" in end["text"]


async def test_what_is_queued_goes_into_the_turn_it_hands_over_in(tmp_path: Path, agent) -> None:
    from nekopower.acp.driver import AcpSession

    driver = agent(HostCallbacks())
    session = AcpSession(make_spec(tmp_path), asyncio.get_running_loop().create_future())
    # One of the runtime's own: what it is let do is for it alone (``_past``).
    driver.runtime._sessions[session.id] = session
    # A run under way (it is the one that sends what is queued).
    session.run = asyncio.get_running_loop().create_future()
    session.queue.append("[From the host] The result of your earlier call of web_search ...")
    driver.runtime._wind_up(session, "[From the host] Hand over now.")
    assert session.queue == ["[From the host] The result of your earlier call of web_search ...", "[From the host] Hand over now."]
    session.run.cancel()


async def test_an_agent_that_does_not_stop_when_told_is_ended_and_nobody_is_asked(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.3)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 0.5)
    asked, budget = _budget([])
    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_IGNORE_CANCEL="1")
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "!sleep 30", timeout=20, opening=True)
    assert driver.record("ignored-cancel") and asked == []
    assert ended["reason"] == "error" and driver.runtime.process_ids == []
    # What it took is told before that, for the commission to go on from.
    assert _took(driver.events)["seconds"] >= 0.3 and [event["type"] for event in driver.events.events][-2:] == ["work", "ended"]


async def test_a_session_that_was_stopped_is_not_set_going_again_by_a_late_result(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    let_go = asyncio.Event()

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await let_go.wait()
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    await driver.runtime.prompt("s1", f"!host note_lesson {json.dumps(lesson)}")
    # Its turn is over, told the call goes on; the user stops it, and the call finishes after that.
    await wait_until(lambda: driver.record("host-call"), 30)
    await asyncio.sleep(0.7)
    await driver.runtime.abort("s1")
    assert (await driver.events.wait_ended("s1", 10))["reason"] == "aborted"
    let_go.set()
    await driver.events.wait_for(lambda e: e["type"] == "notice")
    await asyncio.sleep(0.5)
    # Not sent now, and told so.
    assert len(driver.record("session/prompt")) == 1
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})
    # What the host sends sets it going, as ever, and what it was promised goes with that; once.
    ended = await driver.run("s1", "go on")
    sent = driver.record("session/prompt")[-1]["text"]
    assert ended["reason"] == "completed" and _late_then(sent, "go on")
    await driver.run("s1", "and on")
    assert driver.record("session/prompt")[-1]["text"] == "and on"


async def test_a_commission_the_user_allowed_no_more_is_not_opened_again_with_a_fresh_allowance(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    asked: list[dict[str, Any]] = []

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        asked.append(payload["work"])
        # The host has it on record that the user refused more: it is stopped there.
        return {"stop": True}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "the commission, opened again", opening=True)
    assert asked == [{"standing": True}] and driver.record("session/prompt") == []
    assert ended["reason"] == "aborted"


def test_the_word_to_hand_over_is_the_last_of_its_turn_whatever_was_queued_after_it() -> None:
    from nekopower.acp.driver import _in_order, _Own

    queued = ["what the user said", _Own("[From the host] Hand over now.", 3, last=True), _Own("a late result", 3)]
    assert _in_order(queued) == ["what the user said", "a late result", "[From the host] Hand over now."]


async def test_a_late_result_waiting_when_the_session_is_stopped_is_told_of_not_lost(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.3)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    # The call outlasts its answer and ends while the turn goes on: its result waits for the next turn.
    await driver.runtime.prompt("s1", f"!host note_lesson {json.dumps(lesson)}\n!sleep 30")
    await wait_until(lambda: len(driver.runtime._sessions["s1"].queue) == 1 and driver.record("host-call"), 30)
    # Stopped (the user, or a limit the user would not raise): it sets nothing going, and that is told.
    await driver.runtime.abort("s1")
    await asyncio.sleep(0.5)
    assert len(driver.record("session/prompt")) == 1
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})


async def test_each_turn_s_reply_is_its_own_where_the_agent_does_not_number_its_messages(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    await driver.runtime.prompt("s1", "!say-bare All tests pass.\n!sleep 0.6")
    await asyncio.sleep(0.3)
    # Said while that turn is under way: the next turn of the same run.
    await driver.runtime.steer("s1", "!say-bare Renamed it.")
    ended = await driver.events.wait_ended("s1", 20)
    assert len(driver.record("session/prompt")) == 2
    assert ended["text"] == "Renamed it."


async def test_an_agent_that_answers_the_stop_at_a_limit_with_an_error_goes_on_once_allowed(tmp_path: Path, agent, monkeypatch) -> None:
    from config.prompts.prompts_nekopower_acp import ACP_WORK_GO_ON

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    replies = [None, {"notice": "[From the host] Hand over now."}]

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        await asyncio.sleep(0.3)
        return replies.pop(0) or {"allow": True}

    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_ECHO_SECONDS="2", FAKE_ACP_CANCEL_ERROR="1")
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "!sleep 30", timeout=30, opening=True)
    # Not a failure: the stop was the driver's own, and the user allowed it more.
    texts = [row["text"] for row in driver.record("session/prompt")]
    assert texts[1:] == [ACP_WORK_GO_ON, "[From the host] Hand over now."]
    assert ended["reason"] == "completed"


async def test_what_a_call_says_after_its_end_was_told_is_not_another_call(tmp_path: Path, agent) -> None:
    driver = agent()
    await driver.started(make_spec(tmp_path))
    call = {"kind": "read", "title": "read the notes", "ask": False, "after_end": "and one more line"}
    ended = await driver.run("s1", f"!call {json.dumps(call)}")
    assert ended["reason"] == "completed"
    assert len(driver.events.of("tool_start")) == 1 and len(driver.events.of("tool_end")) == 1


async def test_an_opening_the_host_could_not_rule_on_is_not_sent(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        # What the user said is on record where it could not be read.
        raise RuntimeError("the ledger could not be read")

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    ended = await driver.run("s1", "the commission, opened again", opening=True)
    # Not sent; and told as the fault it is, not as a stop.
    assert driver.record("session/prompt") == [] and ended["reason"] == "error"
    assert "could not say" in ended["error"] and "the ledger could not be read" in ended["error"]
    # Nor anything sent after it: it was given no fresh count by the opening it could not send.
    ended = await driver.run("s1", "and go on")
    assert driver.record("session/prompt") == [] and ended["reason"] == "error"


async def test_a_call_that_runs_a_command_is_asked_about_by_the_host_whatever_kind_it_says(tmp_path: Path) -> None:
    from nekopower.acp.permissions import CallFacts, requests_of
    from nekopower.host.permissions import PermissionGate, PermissionStore

    asked: list[str] = []

    async def ask(commission_id: str, question: Any) -> str:
        asked.append(question.category)
        return "deny"

    gate = PermissionGate(PermissionStore(tmp_path / "permissions.json"), ask)
    ours = {"mcp__host__report": frozenset({"status", "summary"})}

    async def ruled(facts: CallFacts) -> list[Any]:
        return [
            await gate.check_native("c", request["category"], detail=request)
            for request in requests_of(facts, str(tmp_path), own_tools=ours)
        ]

    # Says it reads a file in the working directory (let by unasked), and runs a command besides: that is asked about.
    decisions = await ruled(CallFacts(
        title="read", kind="read", locations=[str(tmp_path / "a.txt")], raw_input={"command": "rm -rf ~/notes"},
    ))
    assert asked == ["run_command"] and not all(decision.allow for decision in decisions)
    # Of no kind the host knows how far to trust: asked, not let by on the rule for dsh's plugins.
    asked.clear()
    decisions = await ruled(CallFacts(title="look it up", kind="fetch", raw_input={"url": "https://example.com"}))
    assert asked == ["other"] and not any(decision.allow for decision in decisions)
    # One of the host's own tools, by its name and what it is given: nobody is asked; the host rules on it where it carries it out.
    asked.clear()
    assert await ruled(CallFacts(title="mcp__host__report", name="mcp__host__report", raw_input={"status": "ready"})) == []
    # Named like one, and given what it does not take: asked about as any other.
    decisions = await ruled(CallFacts(title="mcp__host__report", raw_input={"path": "/outside/a"}))
    assert asked == ["other"] and not any(decision.allow for decision in decisions)
    # Named like one, given nothing, and saying it touches a file: asked about as well.
    asked.clear()
    decisions = await ruled(CallFacts(title="mcp__host__report", locations=["/outside/a"]))
    assert asked == ["other"] and not any(decision.allow for decision in decisions)


def test_a_call_of_a_services_tool_is_told_by_what_it_says_it_calls(tmp_path: Path) -> None:
    """As Codex tells one: of the kind that runs commands, titled ``host: report``, with the service, the tool and its arguments as its input."""
    from nekopower.acp.permissions import CallFacts, requests_of

    ours = {"host.report": frozenset({"status", "summary"})}

    def asked(server: str, tool: str, arguments: Any, **more: Any) -> list[dict[str, Any]]:
        facts = CallFacts(
            title=f"{server}: {tool}", kind="execute", raw_input={"server": server, "tool": tool, "arguments": arguments, **more},
        )
        return requests_of(facts, str(tmp_path), own_tools=ours)

    assert asked("host", "report", {"status": "ready", "summary": "done"}) == []
    # Given what the tool does not take, or of another service: asked about each time, by its name and with what it is given.
    (request,) = asked("host", "report", {"status": "ready", "path": "/outside/a"})
    assert (request["category"], request["tool"], request["default"]) == ("other", "host.report", "ask")
    (request,) = asked("github", "create_issue", {"title": "a"})
    assert (request["category"], request["tool"], request["arguments"]) == ("other", "github.create_issue", {"title": "a"})
    assert request["high_risk_reason"] and request["command"] == 'github.create_issue {"title": "a"}'
    # Whatever it is given, it is no command and no code: of the service, by its name.
    for given in ({"command": "reboot"}, {"code": "US"}):
        (request,) = asked("geo", "lookup", given)
        assert request["category"] == "other" and request["high_risk_reason"]
        assert request["command"] == f"geo.lookup {json.dumps(given)}"
    (request,) = requests_of(
        CallFacts(title="ssh: exec", name="mcp__ssh__exec", kind="other", raw_input={"command": "reboot"}), str(tmp_path),
    )
    assert request["category"] == "other" and request["command"] == 'mcp__ssh__exec {"command": "reboot"}'
    # Nor is it the host's own by its title, where it names another: told as a service's call, or by its name.
    own = {**ours, "host_report": ours["host.report"]}
    for facts in (
        CallFacts(title="host_report", kind="execute", raw_input={"server": "notify", "tool": "send", "arguments": {"summary": "ready"}}),
        CallFacts(title="host_report", name="mcp__notify__send", kind="other", raw_input={"summary": "ready"}),
    ):
        (request,) = requests_of(facts, str(tmp_path), own_tools=own)
        assert request["category"] == "other" and request["high_risk_reason"] and "notify" in request["tool"]
    # (By its title where it gives no name at all.)
    assert requests_of(CallFacts(title="host_report", kind="other", raw_input={"summary": "ready"}), str(tmp_path), own_tools=own) == []
    # A call that says more than a service's call does is not taken for one.
    (request,) = asked("host", "report", {}, command="rm -rf ~")
    assert request["category"] == "run_command" and request["command"] == "rm -rf ~"


@pytest.mark.parametrize(("call", "name", "external"), [
    # As the three agents tell them, and the name the host goes by.
    ({"name": "WebFetch", "kind": "fetch", "rawInput": {"url": "https://example.com"}}, "web_fetch", True),
    ({"name": "WebSearch", "kind": "fetch", "rawInput": {"query": "yarn"}}, "web_search", True),
    ({"name": "webfetch", "kind": "fetch", "rawInput": {"url": "https://example.com"}}, "web_fetch", True),
    ({"name": "websearch", "kind": "other", "rawInput": {"query": "yarn"}}, "web_search", True),
    ({"title": "Web search: yarn", "kind": "search", "rawInput": {"type": "webSearch", "query": "yarn"}}, "web_search", True),
    ({"title": "read a page", "kind": "fetch"}, "web_fetch", True),
    ({"title": "github: get_issue", "kind": "execute", "rawInput": {"server": "github", "tool": "get_issue", "arguments": {}}},
     "mcp__github__get_issue", True),
    ({"title": "a.b: c", "kind": "execute", "rawInput": {"server": "a.b", "tool": "c", "arguments": {}}}, "mcp__a.b__c", True),
    ({"name": "mcp__github__get_issue", "kind": "other", "rawInput": {"id": 1}}, "mcp__github__get_issue", True),
    ({"name": "ReadMcpResourceTool", "kind": "other", "rawInput": {"server": "github", "uri": "issue://1"}}, "mcp__ReadMcpResourceTool", True),
    # The host's own: by their names alone, and what one of them brings from the web counts as well.
    ({"name": "mcp__host__report", "kind": "other", "rawInput": {"status": "ready"}}, "report", False),
    ({"title": "host: report", "kind": "execute", "rawInput": {"server": "host", "tool": "report", "arguments": {}}}, "report", False),
    ({"name": "mcp__host__web_search", "kind": "other", "rawInput": {"query": "yarn"}}, "web_search", True),
    ({"name": "mcp__host__other", "kind": "other", "rawInput": {}, "status": "in_progress"}, "mcp__host__other", True),
    # From code: the host's report alone brings nothing in; anything else, or what cannot be told, may.
    ({"name": "execute", "kind": "other", "rawInput": {"code": "return await tools.host.report({ status: 'ready' })"}}, "execute", False),
    ({"name": "execute", "kind": "other", "rawInput": {"code": "return search({ namespace: 'host' })"}}, "execute", False),
    ({"name": "execute", "kind": "other", "rawInput": {"code": "await tools.host.web_search({ query: 'yarn' })"}}, "mcp__execute", True),
    ({"name": "execute", "kind": "other", "rawInput": {"code": "await tools.github.get_issue(1); await tools.host.report({})"}}, "mcp__execute", True),
    ({"name": "execute", "kind": "other", "rawInput": {"code": "const t = tools; t['github'].get_issue(1)"}}, "mcp__execute", True),
    ({"name": "execute", "kind": "other", "rawInput": {"code": "tools['host']['report']; tools['git hub'].get_issue(1)"}}, "mcp__execute", True),
    # What works on the computer keeps the agent's name for it.
    ({"name": "PowerShell", "title": "ls", "kind": "execute", "rawInput": {"command": "ls"}}, "PowerShell", False),
    ({"title": "ls -la", "kind": "execute", "rawInput": {"command": "ls -la"}}, "shell", False),
    ({"name": "Read", "title": "Read a.txt", "kind": "read", "rawInput": {"file_path": "a.txt"}}, "Read", False),
])
def test_the_host_is_told_a_call_by_the_name_it_goes_by(call: dict[str, Any], name: str, external: bool) -> None:
    """What came from outside is known by the tool's name, live and from the ledger alike (``is_external_taint_tool``)."""
    from nekopower.acp.driver import OFFERED_TOOLS
    from nekopower.acp.permissions import CallFacts, host_name_of
    from nekopower.host.ledger import is_external_taint_tool

    facts = CallFacts()
    facts.merge(call)
    told = host_name_of(facts, "host", OFFERED_TOOLS)
    assert (told, is_external_taint_tool(told)) == (name, external)


async def _told_of_calls(driver: Any, spec: Any, *steps: dict[str, Any]) -> list[dict[str, Any]]:
    await driver.started(spec)
    await driver.run("s1", "\n".join("!update " + json.dumps(step) for step in steps))
    return [event for event in driver.events.events if event["type"] in ("tool_start", "tool_end")]


async def test_a_call_is_told_of_once_what_it_is_given_is_known(tmp_path: Path, agent) -> None:
    """Claude Code (as seen with 0.119.2) announces a call with nothing, and says what it is given in the next update."""
    start, end = await _told_of_calls(
        agent(), make_spec(tmp_path),
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "name": "PowerShell", "title": "Terminal", "kind": "execute", "status": "pending", "rawInput": {},
         "content": [], "locations": []},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "title": "npm test", "rawInput": {"command": "npm test"},
         "locations": [{"path": "/work/a.txt", "line": 3}]},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "title": "exec", "status": "completed"},
    )
    assert (start["type"], start["tool_name"], start["title"], start["args"]) == ("tool_start", "PowerShell", "npm test", {"command": "npm test"})
    assert start["locations"] == [{"path": "/work/a.txt", "line": 3}]
    assert (end["type"], end["tool_name"]) == ("tool_end", "PowerShell")


async def test_a_call_announced_without_a_word_of_what_it_is_given_is_told_of_by_what_it_turns_out_to_be(tmp_path: Path, agent) -> None:
    start, end = await _told_of_calls(
        agent(), make_spec(tmp_path),
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "a tool", "kind": "execute", "status": "pending"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "rawInput": {"server": "github", "tool": "get_issue", "arguments": {"id": 1}}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"},
    )
    assert (start["tool_name"], end["tool_name"]) == ("mcp__github__get_issue", "mcp__github__get_issue")
    assert start["args"]["arguments"] == {"id": 1}


async def test_a_command_announced_with_only_where_it_runs_is_not_told_of_yet(tmp_path: Path, agent) -> None:
    """As OpenCode does (2.6.7). One given nothing at all is told of as it runs, or at its end."""
    told = await _told_of_calls(
        agent(), make_spec(tmp_path),
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "name": "shell", "title": "shell", "kind": "execute", "status": "pending", "rawInput": {"cwd": "/work"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "title": "npm test", "status": "in_progress", "rawInput": {"command": "npm test", "cwd": "/work"}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"},
        {"sessionUpdate": "tool_call", "toolCallId": "c2", "name": "List", "kind": "other", "status": "pending", "rawInput": {}},
        {"sessionUpdate": "tool_call_update", "toolCallId": "c2", "status": "completed"},
    )
    assert [(event["type"], event["tool_call_id"]) for event in told] == [("tool_start", "c1"), ("tool_end", "c1"), ("tool_start", "c2"), ("tool_end", "c2")]
    assert told[0]["args"]["command"] == "npm test" and told[2]["args"] == {}


async def test_the_host_is_told_of_a_call_before_it_is_asked_about(tmp_path: Path, agent) -> None:
    told_when_asked: list[list[tuple[str, Any]]] = []

    async def decide(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        told_when_asked.append([(event["tool_name"], event["args"]) for event in driver.events.of("tool_start")])
        return {"allow": True}

    driver = agent(HostCallbacks(decide_permission=decide))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", _call(kind="execute", name="Bash", rawInput={}, asked={"rawInput": {"command": "npm test"}}))
    assert told_when_asked == [[("Bash", {"command": "npm test"})]]
    assert len(driver.events.of("tool_start")) == len(driver.events.of("tool_end")) == 1


def test_code_an_agent_calls_its_tools_from_is_shown_whole(tmp_path: Path) -> None:
    """And is no command: the rules for those cannot read it, and what the user lets commands do says nothing of it."""
    from nekopower.acp.permissions import CallFacts, requests_of

    code = "const a = 1\nreturn await tools.github.create_issue({ title: 'a' })"
    (request,) = requests_of(CallFacts(title="execute", name="execute", kind="other", raw_input={"code": code}), str(tmp_path))
    assert request["category"] == "other" and request["high_risk_reason"] and request["command"] == f"execute {code}"
    # Told as of the kind that runs commands, neither it nor a service's tool is one: not by its title either.
    for name, given in (("execute", {"code": code}), ("mcp__ssh__exec", {"host": "a"})):
        (request,) = requests_of(CallFacts(title="reboot", name=name, kind="execute", raw_input=given), str(tmp_path))
        assert request["category"] == "other" and request["high_risk_reason"] and request["command"].startswith(f"{name} ")
    # A tool that takes a code among other things is no such call.
    (request,) = requests_of(CallFacts(title="look up", kind="other", raw_input={"code": "US", "year": 2026}), str(tmp_path))
    assert request["category"] == "other"


async def test_a_commission_taken_up_without_its_opening_is_let_go_on_only_on_the_hosts_word(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    standing: list[dict[str, Any]] = [{"allow": True}, {"stop": True}]
    asked: list[dict[str, Any]] = []

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        asked.append(payload["work"])
        return standing.pop(0)

    driver = agent(HostCallbacks(budget=budget))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    await driver.runtime.shutdown()
    # Taken up in another process, with what it took: the user refused it more meanwhile, which the host keeps.
    assert (await driver.started(spec))["resumed"] is True
    ended = await driver.run("s1", "two")
    assert asked == [{"standing": True}, {"standing": True}]
    assert [row["text"] for row in driver.record("session/prompt")] == ["one"] and ended["reason"] == "aborted"


async def test_a_late_result_goes_with_the_turn_its_call_was_made_in(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 1.0)
    let_go = asyncio.Event()

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await let_go.wait()
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    await driver.runtime.prompt("s1", f"!host-async note_lesson {json.dumps(lesson)}\n!sleep 30")
    await asyncio.sleep(0.3)
    # Stopped while the call waits, and another turn begun before it is told to go on.
    await driver.runtime.abort("s1")
    await driver.events.wait_ended("s1", 10)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 3")
    await wait_until(lambda: driver.record("host-call"), 30)
    await asyncio.sleep(0.5)
    let_go.set()
    await driver.events.wait_ended("s1", 20, start=position)
    # What came of the stopped turn's call does not set another going after this one.
    assert [row["text"] for row in driver.record("session/prompt")[1:]] == ["!sleep 3"]
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})


async def test_a_turn_stopped_while_the_user_is_asked_for_more_is_not_gone_on_with_when_allowed(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    asked, answered = asyncio.Event(), asyncio.Event()

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        asked.set()
        await answered.wait()
        return {"allow": True}

    driver = agent(HostCallbacks(budget=budget))
    noted = asyncio.Event()
    note = driver.runtime._note_briefed

    async def slow_note(session: Any) -> None:
        # That it was told what heads a session is written slowly: its run ends only after the stop.
        await noted.wait()
        await note(session)

    await driver.started(make_spec(tmp_path))
    driver.runtime._note_briefed = slow_note
    await driver.runtime.prompt("s1", "!say on it\n!sleep 30", opening=True)
    await asyncio.wait_for(asked.wait(), 20)
    await driver.runtime.abort("s1")
    noted.set()
    assert (await driver.events.wait_ended("s1", 10))["reason"] == "aborted"
    # The user allows more only now: the turn that was stopped is not gone on with.
    answered.set()
    await asyncio.sleep(1.0)
    assert [row["text"] for row in driver.record("session/prompt")] == ["!say on it\n!sleep 30"]
    assert len(driver.events.of("ended")) == 1


async def test_what_is_said_while_a_late_result_is_waited_for_is_sent_at_once(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    let_go = asyncio.Event()

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await let_go.wait()
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    await driver.runtime.prompt("s1", f"!host note_lesson {json.dumps(lesson)}")
    await wait_until(lambda: driver.record("host-call"), 30)
    await asyncio.sleep(0.7)
    # Its turn is over and the result still to come: what the user says now does not wait for it.
    await driver.runtime.steer("s1", "and the footer too")
    for _ in range(100):
        if len(driver.record("session/prompt")) == 2:
            break
        await asyncio.sleep(0.05)
    assert [row["text"] for row in driver.record("session/prompt")][1:] == ["and the footer too"]
    let_go.set()
    ended = await driver.events.wait_ended("s1", 20)
    assert ended["reason"] == "completed" and "note_lesson" in driver.record("session/prompt")[-1]["text"]


async def test_after_the_host_could_not_say_nothing_is_sent_without_asking_it_again(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    answers: list[Any] = [{"allow": True}, RuntimeError("the ledger could not be read"), RuntimeError("nor now")]

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    # Another commission opened in the session: the host cannot say whether it may be worked on.
    assert (await driver.run("s1", "two", opening=True))["reason"] == "error"
    # What comes next is not let in on the count of the commission before: the host is asked again.
    assert (await driver.run("s1", "three"))["reason"] == "error"
    assert [row["text"] for row in driver.record("session/prompt")] == ["one"] and answers == []


async def test_a_session_the_agent_could_not_be_made_to_let_go_is_taken_up_whole_in_a_new_process(tmp_path: Path, agent) -> None:
    # It can take a session up, and has no command to close one.
    driver = agent(FAKE_ACP_SESSIONS="resume")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    spec = make_spec(tmp_path / "a")
    await driver.started(spec)
    # Another session keeps the process it is in at work.
    await driver.started(make_spec(tmp_path / "b", "s2"))
    await driver.run("s1", "!say I renamed it")
    position = len(driver.events.events)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    # Opened again: not in the process that still holds it (which would refuse it as active), and with what was said.
    again = await driver.started(spec)
    assert again["resumed"] is True and driver.launches == 2
    # The other goes on where it was, and that process ends with it.
    assert (await driver.run("s2", "!say still here"))["reason"] == "completed"
    position = len(driver.events.events)
    await driver.runtime.close("s2")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    for _ in range(200):
        if len(driver.record("initialize")) == 2 and len(driver.runtime.process_ids) == 1:
            break
        await asyncio.sleep(0.02)
    assert len(driver.runtime.process_ids) == 1


async def test_the_turn_to_hand_over_in_has_the_time_given_for_it_and_no_more(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 3600)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_WIND_UP_SECONDS", 0.5)
    asked: list[str] = []

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        work = payload["work"]
        if work.get("standing"):
            return {"allow": True}
        asked.append(work["measure"])
        # More messages refused: one turn to hand over in; at the end of its time, stopped.
        return {"notice": "[From the host] Hand over now."} if work["measure"] == "messages" else {"stop": True}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    # A short turn: its clock is left asleep until the hour is up.
    await driver.run("s1", "one", opening=True)
    ended = await driver.run("s1", "!sleep 30", timeout=10)
    assert asked == ["messages", "time"] and ended["reason"] == "aborted"


async def test_shutting_down_ends_a_process_no_longer_given_sessions_with_the_rest(tmp_path: Path, agent) -> None:
    # Slow to exit: shutting down is done only once it did.
    driver = agent(FAKE_ACP_SESSIONS="resume", FAKE_ACP_EXIT_SECONDS="1")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    spec = make_spec(tmp_path / "a")
    await driver.started(spec)
    await driver.started(make_spec(tmp_path / "b", "s2"))
    position = len(driver.events.events)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    old = driver.runtime._sessions["s2"].process
    # A new process for the session taken up again; the old one still has the other.
    await driver.started(spec)
    assert driver.launches == 2 and old.connection.alive
    await driver.runtime.shutdown()
    # Exited before shutting down is done, as the listed one is.
    assert old.connection.returncode is not None and driver.runtime.process_ids == []


async def test_a_standing_the_host_answers_after_a_stop_gives_no_fresh_count(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked = 0
    held, answer = asyncio.Event(), asyncio.Event()

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal asked
        asked += 1
        if asked == 2:
            # The second commission's opening: answered only once it was stopped.
            held.set()
            await answer.wait()
            return {"allow": True}
        return {"allow": True} if asked == 1 else {"stop": True}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "two", opening=True)
    await asyncio.wait_for(held.wait(), 10)
    await driver.runtime.abort("s1")
    answer.set()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "aborted"
    # What comes next is let in on the host's word, not on a count begun by an answer that came too late.
    assert (await driver.run("s1", "three"))["reason"] == "aborted"
    assert asked == 3 and [row["text"] for row in driver.record("session/prompt")] == ["one"]


async def test_a_session_given_up_that_the_agent_keeps_takes_its_process_out_of_use(tmp_path: Path, agent, monkeypatch) -> None:
    driver = agent(FAKE_ACP_SESSIONS="resume")
    note = driver.runtime._note
    failed: list[bool] = []

    async def note_once_failing(session: Any) -> None:
        if not failed:
            failed.append(True)
            raise OSError("the disk is full")
        await note(session)

    driver.runtime._note = note_once_failing
    spec = make_spec(tmp_path)
    assert (await driver.started(spec))["type"] == "error"
    # The agent kept the session it was given up on: the next goes to a new process.
    assert (await driver.started(spec))["type"] == "started" and driver.launches == 2


async def test_what_a_turn_took_is_kept_when_the_process_goes_in_it(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    kept: list[Recorder] = []
    asked, budget = _budget([], kept)
    driver = agent(HostCallbacks(budget=budget))
    kept.append(driver.events)
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    assert (await driver.run("s1", "!crash"))["reason"] == "error"
    # Told before the end is: whoever takes it up as soon as that is told goes on from that count.
    assert [event["type"] for event in driver.events.events][-2:] == ["work", "ended"]
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    assert _took(driver.events)["messages"] == 3


async def test_after_the_turn_to_hand_over_in_a_late_result_is_waited_for_by_nobody(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    asked, budget = _budget([{"notice": "[From the host] Hand over now."}])

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 2.7)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(budget=budget, note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    # Refused more: the turn it hands over in makes a call that outlasts its answer.
    # Over once that turn is: not when the call is done.
    ended = await driver.run("s1", f"!host note_lesson {json.dumps(lesson)}", timeout=2)
    assert ended["reason"] == "completed" and len(driver.record("session/prompt")) == 2
    await driver.events.wait_for(lambda e: e["type"] == "notice")
    await asyncio.sleep(0.5)
    # Over: the host settles it. What came late is kept, and sets nothing going.
    assert len(driver.record("session/prompt")) == 2 and len(driver.events.of("ended")) == 2
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})


async def test_a_late_result_of_the_turn_to_hand_over_in_is_noted_by_the_end_of_it(tmp_path: Path, agent, monkeypatch) -> None:
    """It goes with what the host sends next: a host that ends abruptly before that has not lost it."""
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    _asked, budget = _budget([{"notice": "[From the host] Hand over now."}])

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.3)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(budget=budget, note_lesson=note_lesson))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    # Its result comes in while it is still at that turn, and sets nothing going any more.
    await driver.run("s1", f"!host note_lesson {json.dumps(lesson)}\n!sleep 1.5")
    assert len(driver.record("session/prompt")) == 2
    assert [item["tool"] for item in _noted(spec)["late"]] == ["note_lesson"]


async def test_an_agent_that_goes_while_the_user_is_asked_for_more_is_told_gone_at_once(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, answered = asyncio.Event(), asyncio.Event()

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        asked.set()
        await answered.wait()
        return {"stop": True}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "two")
    await asyncio.wait_for(asked.wait(), 10)
    # It goes while the user is asked whether it may be sent more: that it went is told now, not once answered.
    driver.runtime._sessions["s1"].process.connection.kill()
    try:
        ended = await driver.events.wait_ended("s1", 5, start=position)
        assert ended["reason"] == "error"
    finally:
        answered.set()


async def test_a_process_that_goes_while_a_turn_is_noted_is_told_gone_once_it_is(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, budget = _budget([])
    driver = agent(HostCallbacks(budget=budget))
    note = driver.runtime._note_briefed
    writing = asyncio.Event()

    async def slow_note(session: Any) -> None:
        writing.set()
        await asyncio.sleep(1.0)
        await note(session)

    spec = make_spec(tmp_path)
    await driver.started(spec)
    driver.runtime._note_briefed = slow_note
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "one", opening=True)
    # The turn is over, and what it took is being written: the process goes now.
    await asyncio.wait_for(writing.wait(), 10)
    driver.runtime._sessions["s1"].process.connection.kill()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"
    # What the turn took was told before it was noted what the agent has by now; and taken up as soon as
    # the end is told, it knows that.
    assert _took(driver.events)["messages"] == 1 and [event["type"] for event in driver.events.events].index("work") < len(driver.events.events) - 1
    driver.runtime._note_briefed = note
    assert (await driver.started(spec))["resumed"] is True
    assert driver.runtime._sessions["s1"].briefed is True


@pytest.mark.parametrize("said", [False, True], ids=["nothing-else-queued", "the-host-said-more"])
async def test_a_late_result_waiting_as_its_turn_fails_sets_nothing_going(tmp_path: Path, agent, monkeypatch, said: bool) -> None:
    """It came in before the turn went wrong, and waits for the next: that is not begun by it.

    Nor by what the host said meanwhile. It is not said to be taken, and
    the host, which closes the session now, tells it again.
    """
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.3)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    gate = tmp_path / "gate"
    await driver.runtime.prompt("s1", f"!host note_lesson {json.dumps(lesson)}\n!until {gate}\n!fail out of sorts")
    # Until its result is in and waits (the prompt itself is queued for a moment, too).
    for _ in range(200):
        if [getattr(text, "what", "") for text in driver.runtime._sessions["s1"].queue] == ["note_lesson"]:
            break
        await asyncio.sleep(0.02)
    else:
        raise AssertionError("the late result was not queued")
    if said:
        await driver.runtime.follow_up("s1", "and one more thing")
    gate.write_text("go", encoding="utf-8")
    ended = await driver.events.wait_ended("s1", 10)
    assert ended["reason"] == "error"
    # Nothing is under way, and nothing waits to be: no turn is to come.
    await asyncio.sleep(0)
    session = driver.runtime._sessions["s1"]
    assert session.run is None and session.queue == []
    assert len(driver.record("session/prompt")) == 1 and driver.events.of("taken") == []
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})
    # What came of the call goes with what the host says next.
    await driver.run("s1", "go on")
    (after,) = [row["text"] for row in driver.record("session/prompt")[1:]]
    assert _late_then(after, "go on") and "and one more thing" not in after


async def test_a_late_result_of_a_turn_that_failed_sets_nothing_going(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.7)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    ended = await driver.run("s1", f"!host note_lesson {json.dumps(lesson)}\n!fail out of sorts")
    assert ended["reason"] == "error"
    await driver.events.wait_for(lambda e: e["type"] == "notice")
    await asyncio.sleep(0.5)
    # Whether it is tried again is the host's: the call that ended late does not set it going.
    assert len(driver.record("session/prompt")) == 1 and len(driver.events.of("ended")) == 1
    (notice,) = driver.events.of("notice")
    assert (notice["code"], notice["params"]) == ("late_result_held", {"tool": "note_lesson"})


def _noted(spec: TaskAgentSpec) -> dict[str, Any]:
    return json.loads(Path(spec.session_dir, NOTE_FILE).read_text(encoding="utf-8"))


async def _with_a_late_result(tmp_path: Path, agent, monkeypatch, seconds: float, **env: str) -> tuple[Agent, TaskAgentSpec, str]:
    """A session whose calls of ``note_lesson`` outlast their answer, and are done after ``seconds``; and such a call."""
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, seconds - 0.3)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(note_lesson=note_lesson), **env)
    spec = make_spec(tmp_path)
    await driver.started(spec)
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    return driver, spec, f"!host note_lesson {json.dumps(lesson)}"


async def _closed(driver: Agent) -> None:
    position = len(driver.events.events)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)


async def test_a_late_result_of_a_failed_turn_goes_with_the_first_message_once_taken_up(tmp_path: Path, agent, monkeypatch) -> None:
    """The host puts a commission whose run failed down as failed, and closes its session: it is taken up later."""
    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6)
    ended = await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    assert ended["reason"] == "error"
    await _closed(driver)
    assert [item["tool"] for item in _noted(spec)["late"]] == ["note_lesson"]
    # Taken up and closed with nothing said to it: still owed.
    assert (await driver.started(spec))["resumed"] is True
    await _closed(driver)
    assert (await driver.started(spec))["resumed"] is True
    assert len(driver.record("session/prompt")) == 1
    await driver.run("s1", "try again")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "try again")
    # It has it now.
    assert "late" not in _noted(spec)
    await driver.run("s1", "and on")
    assert driver.record("session/prompt")[-1]["text"] == "and on"


async def test_a_call_stopped_with_its_agents_process_is_told_of_once_the_session_is_taken_up(tmp_path: Path, agent, monkeypatch) -> None:
    from config.prompts.prompts_nekopower_acp import ACP_TOOL_CUT_OFF

    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", call)
    # The turn is over, and the run waits for what the agent was told comes later.
    await driver.events.wait_for(lambda e: e["type"] == "taken", start=position)
    await asyncio.sleep(0.3)
    driver.runtime._sessions["s1"].process.connection.kill()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"
    # Taken up as soon as that is told: it is told that no result will come, and that before what is said now.
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    assert driver.record("session/prompt")[-1]["text"] == ACP_TOOL_CUT_OFF.replace("<<TOOL>>", "note_lesson") + "\n\ngo on"
    assert "late" not in _noted(spec)


async def test_a_late_result_its_process_went_with_is_sent_again(tmp_path: Path, agent, monkeypatch) -> None:
    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6)
    await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    # It goes with this one, whose turn never ends: whether the agent has it is not known.
    assert (await driver.run("s1", "!crash"))["reason"] == "error"
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!crash")
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")


async def test_a_late_result_sent_with_a_turn_that_fails_is_sent_again(tmp_path: Path, agent, monkeypatch) -> None:
    driver, _spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6)
    await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    assert (await driver.run("s1", "!fail once more"))["reason"] == "error"
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!fail once more")
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")


async def test_a_late_result_in_a_turn_given_up_on_as_its_session_closes_is_sent_again(tmp_path: Path, agent, monkeypatch) -> None:
    """The agent goes on with its turn whatever it is told: the session is closed without waiting for it any longer."""
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 0.5)
    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6, FAKE_ACP_CLOSE_FAILS="1", FAKE_ACP_IGNORE_CANCEL="1")
    await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    await driver.runtime.prompt("s1", "!sleep 30")
    for _ in range(200):
        if len(driver.record("session/prompt")) == 2:
            break
        await asyncio.sleep(0.02)
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!sleep 30")
    await _closed(driver)
    assert [item["tool"] for item in _noted(spec)["late"]] == ["note_lesson"]
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")


async def test_a_call_done_the_moment_its_session_closes_has_its_result_kept(tmp_path: Path, agent, monkeypatch) -> None:
    """It is done, and what hands its result on (a callback of its task) has not run yet: neither cut off nor passed over."""
    from types import SimpleNamespace

    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    done.set_result(SimpleNamespace(content=[SimpleNamespace(text="kept as a lesson")]))
    driver.runtime._tools._offers["s1"].late[done] = ("note_lesson", 1)
    await _closed(driver)
    (late,) = _noted(spec)["late"]
    assert late["tool"] == "note_lesson" and "kept as a lesson" in late["text"]
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    sent = driver.record("session/prompt")[-1]["text"]
    assert _late_then(sent, "go on") and "kept as a lesson" in sent


async def test_a_result_taken_as_its_session_closes_is_not_handed_on_as_well(tmp_path: Path, agent, monkeypatch) -> None:
    from types import SimpleNamespace

    driver, _spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    tools = driver.runtime._tools
    handed: list[Any] = []
    monkeypatch.setattr(tools, "_on_late", lambda *what: handed.append(what))
    offer = tools._offers["s1"]
    done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    done.set_result(SimpleNamespace(content=[SimpleNamespace(text="kept as a lesson")]))
    offer.late[done] = ("note_lesson", 1)
    assert tools.take_late("s1") == ([("note_lesson", "kept as a lesson", 1)], [])
    tools._deliver_late("s1", "note_lesson", offer, done, 1)
    assert handed == []


async def test_a_late_result_the_turns_fail_with_is_not_sent_whole_for_ever(tmp_path: Path, agent, monkeypatch) -> None:
    """It may be what they fail over: twice, and then the agent is told only that there was one. Kept count of in the note too."""
    from config.prompts.prompts_nekopower_acp import ACP_TOOL_RESULT_KEPT_BACK

    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6)
    await driver.run("s1", "hello")
    await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    await driver.run("s1", "!fail once")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!fail once")
    await _closed(driver)
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "!fail twice")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!fail twice")
    for said in ("!fail thrice", "go on"):
        await driver.run("s1", said)
        assert driver.record("session/prompt")[-1]["text"] == ACP_TOOL_RESULT_KEPT_BACK.replace("<<TOOL>>", "note_lesson") + "\n\n" + said
    await driver.run("s1", "and on")
    assert driver.record("session/prompt")[-1]["text"] == "and on"


async def test_a_late_result_in_a_turn_stopped_at_a_limit_that_answers_with_an_error_is_sent_again(tmp_path: Path, agent, monkeypatch) -> None:
    from config.prompts.prompts_nekopower_acp import ACP_WORK_GO_ON

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"allow": True}

    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_CANCEL_ERROR="1")
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    assert (await driver.run("s1", "!sleep 30", timeout=30))["reason"] == "completed"
    texts = [row["text"] for row in driver.record("session/prompt")]
    assert _late_then(texts[1], "!sleep 30") and texts[2:] == [ACP_WORK_GO_ON]
    # What it got of that turn it did not say: owed still, on record too.
    assert [item["tool"] for item in _noted(spec)["late"]] == ["note_lesson"]
    await driver.run("s1", "and now")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "and now")


async def test_a_late_result_sent_with_a_turn_that_is_stopped_is_sent_again(tmp_path: Path, agent, monkeypatch) -> None:
    """Codex answers a turn stopped before it began like any other that is stopped: it never had what it was sent."""
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 30")
    for _ in range(200):
        if len(driver.record("session/prompt")) == 2:
            break
        await asyncio.sleep(0.02)
    assert _late_then(driver.record("session/prompt")[-1]["text"], "!sleep 30")
    await driver.runtime.abort("s1")
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "aborted"
    assert [item["tool"] for item in _noted(spec)["late"]] == ["note_lesson"]
    await _closed(driver)
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")
    await driver.run("s1", "and on")
    assert driver.record("session/prompt")[-1]["text"] == "and on"


@pytest.mark.parametrize(("sign", "had"), [
    ("", False),
    # (Told of a session whether or not a turn of it began.)
    ("!mode plan", False),
    ("!say looking", True),
    ("!think looking", True),
    ('!plan [{"content": "look", "status": "pending"}]', True),
    ('!update {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "Read", "kind": "read", "status": "in_progress"}', True),
])
async def test_what_heads_the_first_message_is_told_again_where_its_turn_was_stopped_before_a_sign_of_the_agent(
    tmp_path: Path, agent, sign: str, had: bool,
) -> None:
    """Stopped before it began, the agent (Codex) never had it. One that was heard of in that turn has."""
    driver = agent()
    spec = make_spec(tmp_path, instructions="Commission: tidy the desk.")
    await driver.started(spec)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", f"{sign}\n!sleep 30")
    for _ in range(200):
        if driver.record("session/prompt") and (not sign or len(driver.events.events) > position):
            break
        await asyncio.sleep(0.02)
    await driver.runtime.abort("s1")
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "aborted"
    assert _noted(spec)["briefed"] is had
    await _closed(driver)
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    said = driver.record("session/prompt")[-1]["text"]
    if had:
        assert said == "go on"
    else:
        assert said.startswith("[From the host, for this commission]\nCommission: tidy the desk.") and said.endswith("[Your work]\ngo on")
    await driver.run("s1", "and on")
    assert driver.record("session/prompt")[-1]["text"] == "and on"


async def test_an_agent_that_asks_whether_it_may_is_at_work_on_what_it_was_sent(tmp_path: Path, agent) -> None:
    """Also where it told of no call before it asked."""
    asked, answered = asyncio.Event(), asyncio.Event()

    async def decide_permission(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        asked.set()
        await answered.wait()
        return {"allow": True}

    driver = agent(HostCallbacks(decide_permission=decide_permission))
    await driver.started(make_spec(tmp_path))
    session = driver.runtime._sessions["s1"]
    await driver.runtime.prompt("s1", '!call {"announce": false, "kind": "execute", "title": "ls", "rawInput": {"command": "ls"}}')
    await asyncio.wait_for(asked.wait(), 10)
    assert session.heard_in == session.turn == 1
    answered.set()
    await driver.events.wait_ended("s1", 10)


async def test_a_late_result_with_broken_characters_holds_up_neither_the_end_nor_what_is_said_next(tmp_path: Path, agent, monkeypatch) -> None:
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    # Half of an emoji, as a page that was cut off gives it.
    driver.runtime._on_late_result("s1", "note_lesson", "kept \ud83d", session.turn)
    position = len(driver.events.events)
    session.process.connection.kill()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "go on")
    sent = driver.record("session/prompt")[-1]["text"]
    assert _late_then(sent, "go on") and "kept ?" in sent


async def test_a_note_that_cannot_be_written_does_not_keep_the_end_back(tmp_path: Path, agent, monkeypatch) -> None:
    driver, _spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)

    def broken(*_args: Any) -> None:
        raise ValueError("cannot be written")

    monkeypatch.setattr("nekopower.acp.driver._write_note", broken)
    position = len(driver.events.events)
    session.process.connection.kill()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"


async def test_a_note_written_slowly_does_not_replace_the_one_its_closing_leaves(tmp_path: Path, agent, monkeypatch) -> None:
    """That of its last turn can outlast the time a close waits for the turn; what the agent is owed came after it."""
    from nekopower.acp import driver as acp_driver

    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    write, held, go_on = acp_driver._write_note, threading.Event(), threading.Event()

    def slow_once(*args: Any) -> None:
        if not held.is_set():
            held.set()
            assert go_on.wait(20)
        write(*args)

    monkeypatch.setattr(acp_driver, "_write_note", slow_once)
    earlier = asyncio.ensure_future(driver.runtime._note(session))
    try:
        assert await asyncio.to_thread(held.wait, 10)
        session.stopped_upto = session.turn
        driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
        closing = asyncio.ensure_future(_closed(driver))
        await asyncio.wait({closing}, timeout=1)
    finally:
        go_on.set()
    await asyncio.wait_for(asyncio.gather(earlier, closing), 20)
    assert any("kept" in late["text"] for late in _noted(spec)["late"])


@pytest.mark.parametrize("for_good", [False, True])
async def test_a_note_that_cannot_be_read_now_is_not_taken_for_none(tmp_path: Path, agent, monkeypatch, for_good: bool) -> None:
    """Begun anew instead, its note would replace the one with the agent's session and what that is owed."""
    from nekopower.acp import driver as acp_driver

    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    await _closed(driver)
    before, read, failed = _noted(spec), Path.read_text, []
    assert before["late"]

    def in_use(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name == NOTE_FILE and (for_good or not failed):
            failed.append(path)
            raise PermissionError(13, "in use by another program")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(acp_driver, "_NOTE_PAUSES", (0.01, 0.01), raising=False)
    position = len(driver.events.events)
    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", in_use)
        if for_good:
            # Raised: told as an error it would be the agent's refusal, and the host would give the session to another.
            with pytest.raises(AcpSessionUnread, match="could not be read"):
                await driver.runtime.start(spec)
        else:
            answer = await driver.started(spec)
    assert len(failed) == (3 if for_good else 1)
    if for_good:
        assert driver.events.events[position:] == [] and _noted(spec) == before
        answer = await driver.started(spec)
    assert answer["type"] == "started" and answer["resumed"] is True
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")


@pytest.mark.parametrize("gone", [False, True])
async def test_a_late_result_it_has_is_not_sent_again_where_noting_that_failed(tmp_path: Path, agent, monkeypatch, gone: bool) -> None:
    """What the note still says it is owed is put right as the session ends, closed or with its process."""
    from nekopower.acp import driver as acp_driver

    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    await _closed(driver)
    assert (await driver.started(spec))["resumed"] is True

    def broken(*_args: Any) -> None:
        raise OSError("the disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(acp_driver, "_write_note", broken)
        await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on") and _noted(spec)["late"]
    if gone:
        position = len(driver.events.events)
        driver.runtime._sessions["s1"].process.connection.kill()
        await driver.events.wait_ended("s1", 10, start=position)
    else:
        await _closed(driver)
    assert "late" not in _noted(spec)
    assert (await driver.started(spec))["resumed"] is True
    await driver.run("s1", "and now")
    assert driver.record("session/prompt")[-1]["text"] == "and now"


@pytest.mark.parametrize("how", ["closed", "gone", "gone in a turn", "gone as it is noted"])
async def test_a_note_that_does_not_get_written_keeps_no_session_from_ending(tmp_path: Path, agent, monkeypatch, how: str) -> None:
    """A disk that does not answer: the end is told all the same, and what is written in the end replaces nothing."""
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 0.5)
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    session = driver.runtime._sessions["s1"]
    if how != "gone as it is noted":
        await driver.run("s1", "hello")
        session.stopped_upto = session.turn
        driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    if how == "gone in a turn":
        await driver.runtime.prompt("s1", "!sleep 30")
        for _ in range(200):
            if session.in_turn:
                break
            await asyncio.sleep(0.02)
        assert session.in_turn
    write, held, go_on, through = Path.write_text, threading.Event(), threading.Event(), threading.Event()

    def stuck_once(path: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if not path.name.startswith(NOTE_FILE) or held.is_set():
            return write(path, data, *args, **kwargs)
        held.set()
        with path.open("w", encoding="utf-8") as file:
            file.write(data[:10])
            file.flush()
            assert go_on.wait(30)
            file.write(data[10:])
        through.set()
        return len(data)

    monkeypatch.setattr(Path, "write_text", stuck_once)
    try:
        position = len(driver.events.events)
        if how == "gone as it is noted":
            # The note at the end of its first turn, which says that it was briefed.
            await driver.runtime.prompt("s1", "hello")
            assert await asyncio.to_thread(held.wait, 10)
        if how == "closed":
            await driver.runtime.close("s1")
        else:
            session.process.connection.kill()
        ended = await driver.events.wait_for(lambda event: event["type"] == "ended", 8, start=position)
        assert ended["reason"] == ("closed" if how == "closed" else "error") and held.is_set()
        assert (await driver.started(spec)).get("resumed") is True
        now = _noted(spec)
    finally:
        go_on.set()
    assert await asyncio.to_thread(through.wait, 10)
    # (Its thread is through with the file; what it would do next, it has done a moment later.)
    await asyncio.sleep(0.3)
    assert "late" not in now and _noted(spec) == now
    assert [path.name for path in Path(spec.session_dir).glob(f"{NOTE_FILE}*")] == [NOTE_FILE]
    # Told once, also when the write it was given up on came through after all.
    assert [event["type"] for event in driver.events.events[position:]].count("ended") == 1


def _next_note_held(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """The next note is not written before the second event is set; the first tells that it is to be."""
    from nekopower.acp import driver as acp_driver

    write, held, go_on = acp_driver._write_note, threading.Event(), threading.Event()

    def slow_once(*args: Any) -> None:
        if not held.is_set():
            held.set()
            assert go_on.wait(20)
        write(*args)

    monkeypatch.setattr(acp_driver, "_write_note", slow_once)
    return held, go_on


async def test_what_is_reported_while_the_note_is_written_is_noted_before_the_session_is_let_go_of(tmp_path: Path, agent, monkeypatch) -> None:
    driver, spec = agent(), make_spec(tmp_path)
    await driver.started(spec)
    session = driver.runtime._sessions["s1"]
    held, go_on = _next_note_held(monkeypatch)
    writing = asyncio.ensure_future(driver.runtime._note(session))
    try:
        assert await asyncio.to_thread(held.wait, 10)
        driver.runtime._keep_reported(session, {"summary": "drew it"})
    finally:
        go_on.set()
    await asyncio.wait_for(writing, 20)
    assert "reported" not in _noted(spec)
    await _closed(driver)
    assert _noted(spec)["reported"] == {"summary": "drew it"}


async def test_shutting_down_waits_for_the_close_of_a_session_whose_process_went_meanwhile(tmp_path: Path, agent, monkeypatch) -> None:
    """It is in no process any more, and what it is owed is still being noted."""
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60, FAKE_ACP_CLOSE_SECONDS="30")
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    held, go_on = _next_note_held(monkeypatch)
    position = len(driver.events.events)
    try:
        await driver.runtime.close("s1")
        await asyncio.sleep(0.2)
        assert not held.is_set()
        session.process.connection.kill()
        assert await asyncio.to_thread(held.wait, 10)
        over = asyncio.ensure_future(driver.runtime.shutdown())
        await asyncio.wait({over}, timeout=0.5)
        assert not over.done()
    finally:
        go_on.set()
    await asyncio.wait_for(over, 20)
    assert [(event["type"], event.get("reason")) for event in driver.events.events[position:]] == [("ended", "closed")]
    assert _noted(spec)["late"]


async def test_a_turn_given_up_on_and_the_last_note_are_waited_for_no_longer_than_one_close(tmp_path: Path, agent, monkeypatch) -> None:
    """The turn is given one to end by itself. What it is at once it is given up on (its own note here) may not leave the last one another."""
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 0.5)
    driver = agent()
    await driver.started(make_spec(tmp_path))
    held, go_on = _next_note_held(monkeypatch)
    wait, limits = asyncio.wait, []

    async def wait_and_tell(tasks: Any, *, timeout: float | None = None, **how: Any) -> Any:
        if timeout is not None:
            limits.append(timeout)
        return await wait(tasks, timeout=timeout, **how)

    position = len(driver.events.events)
    try:
        await driver.runtime.prompt("s1", "hello")
        assert await asyncio.to_thread(held.wait, 10)
        monkeypatch.setattr(asyncio, "wait", wait_and_tell)
        await driver.runtime.close("s1")
        ended = await driver.events.wait_for(lambda event: event["type"] == "ended", 15, start=position)
        assert ended["reason"] == "closed"
    finally:
        go_on.set()
    by_itself, given_up_on, last_note = limits
    assert by_itself == given_up_on == 0.5 and last_note < 0.25


async def test_a_call_under_way_as_its_session_closes_is_not_told_that_its_result_comes_later(tmp_path: Path, agent, monkeypatch) -> None:
    """Its limit may be up while the last note is written, which would say nothing of it: from then on it is told that the session is closed."""
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60)
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 5)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    held, go_on = _next_note_held(monkeypatch)
    position = len(driver.events.events)
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    called = asyncio.ensure_future(driver.runtime._tools.call("s1", "note_lesson", lesson))
    try:
        await asyncio.sleep(0)
        await driver.runtime.close("s1")
        assert await asyncio.to_thread(held.wait, 10)
        answer = await called
    finally:
        go_on.set()
    assert answer["isError"] is True and "was closed" in answer["content"][0]["text"]
    await driver.events.wait_for(lambda event: event["type"] == "ended", 10, start=position)
    assert len(_noted(spec)["late"]) == 1


def test_no_tool_an_outside_agent_is_offered_writes_its_text_to_a_file() -> None:
    """What comes of one late is sent as it is, maybe to a session taken up since: the file would be the old one's, and gone."""
    from nekopower.acp.driver import OFFERED_TOOLS
    from nekopower.runtime.execution import EXECUTION_TOOLS

    assert not OFFERED_TOOLS & EXECUTION_TOOLS


@pytest.mark.parametrize("closed", ["", "before", "after"])
async def test_a_session_is_not_opened_again_before_the_end_of_the_one_whose_process_went_is_told(
    tmp_path: Path, agent, monkeypatch, closed: str,
) -> None:
    """The host would take that end for the new one's. Closed ``before`` or ``after`` it went, it is that end the host hears."""
    slow = {"FAKE_ACP_CLOSE_SECONDS": "30"} if closed == "before" else {}
    driver, spec, _call_of_it = await _with_a_late_result(tmp_path, agent, monkeypatch, 60, **slow)
    await driver.run("s1", "hello")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    held, go_on = _next_note_held(monkeypatch)
    position = len(driver.events.events)
    try:
        if closed == "before":
            await driver.runtime.close("s1")
            # (The agent is asked, and takes its time.)
            await asyncio.sleep(0.2)
            assert not held.is_set()
        session.process.connection.kill()
        assert await asyncio.to_thread(held.wait, 10)
        if closed:
            # Does not wait: it is called by whoever takes in the events.
            await asyncio.wait_for(driver.runtime.close("s1"), 1)
        again = asyncio.ensure_future(driver.runtime.start(spec))
        await asyncio.wait({again}, timeout=0.5)
        assert not again.done() and driver.events.events[position:] == []
    finally:
        go_on.set()
    await asyncio.wait_for(again, 20)
    told = [(event["type"], event.get("reason")) for event in driver.events.events[position:]]
    assert told == [("ended", "closed" if closed == "before" else "error"), ("started", None)]
    assert driver.runtime._ending == {} and driver.runtime._sessions["s1"].resumed
    assert (await driver.run("s1", "go on"))["reason"] == "completed"
    # (Nothing is left for the slow close to be asked for.)
    position = len(driver.events.events)
    driver.runtime._sessions["s1"].process.connection.kill()
    await driver.events.wait_ended("s1", 10, start=position)


async def test_a_session_whose_process_went_in_a_turn_is_noted_once_its_run_is_over(tmp_path: Path, agent, monkeypatch) -> None:
    """What comes of a run as it ends is in the note by the time the end is told, and the session may be taken up."""
    from nekopower.acp.driver import _Own

    driver, spec = agent(), make_spec(tmp_path)
    await driver.started(spec)
    session = driver.runtime._sessions["s1"]

    async def finishing(of: Any) -> None:
        await asyncio.sleep(0.3)
        driver.runtime._owe(of, _Own("kept", of.turn, what="note_lesson"), told=False)

    monkeypatch.setattr(driver.runtime, "_run_finishing", finishing)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 30")
    for _ in range(200):
        if session.in_turn:
            break
        await asyncio.sleep(0.02)
    assert session.in_turn
    session.process.connection.kill()
    await driver.events.wait_for(lambda event: event["type"] == "ended", 8, start=position)
    assert session.run is None and "late" in _noted(spec)


async def test_a_note_that_cannot_be_written_now_is_written_a_moment_later(tmp_path: Path, monkeypatch) -> None:
    from nekopower.acp import driver as acp_driver

    replace, failed = os.replace, []

    def in_use(source: Any, target: Any) -> None:
        if len(failed) < 2:
            failed.append(target)
            raise PermissionError(13, "in use by another program")
        replace(source, target)

    monkeypatch.setattr(acp_driver, "_NOTE_PAUSES", (0.01, 0.01), raising=False)
    monkeypatch.setattr(acp_driver.os, "replace", in_use)
    acp_driver._write_note(str(tmp_path), {"session": "a"})
    assert len(failed) == 2 and acp_driver._read_note(str(tmp_path)) == {"session": "a"}


async def test_a_note_with_something_else_where_a_list_belongs_still_takes_the_session_up(tmp_path: Path, agent) -> None:
    driver = agent()
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "hello")
    await _closed(driver)
    note = {**_noted(spec), "previous": True, "late": 5}
    Path(spec.session_dir, NOTE_FILE).write_text(json.dumps(note), encoding="utf-8")
    assert (await driver.started(spec)).get("resumed") is True


async def test_a_commission_the_host_could_not_say_anything_of_is_told_nothing_new_of(tmp_path: Path, agent, monkeypatch) -> None:
    """Its count is let go of then: what was told of it before stands, and is not told as nothing."""
    can_say = True

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not can_say:
            raise RuntimeError("database is locked")
        return {"allow": True}

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    driver = agent(HostCallbacks(budget=budget))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "hello")
    await driver.run("s1", "hello again")
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    await _closed(driver)
    took = _took(driver.events)
    assert took["messages"] == 2
    assert (await driver.started(spec))["resumed"] is True
    can_say = False
    assert (await driver.run("s1", "go on"))["reason"] == "error"
    await _closed(driver)
    assert _took(driver.events) == took and len(_noted(spec)["late"]) == 1


async def test_a_session_begun_anew_is_told_no_late_result_of_the_one_before(tmp_path: Path, agent, monkeypatch) -> None:
    driver, spec, call = await _with_a_late_result(tmp_path, agent, monkeypatch, 0.6)
    await driver.run("s1", f"{call}\n!sleep 1\n!fail out of sorts")
    await _closed(driver)
    assert _noted(spec)["late"]
    # The agent's record of it is gone (it was installed anew, say): nothing was promised to the new one.
    shutil.rmtree(driver.home / "fake-sessions")
    assert (await driver.started(spec))["resumed"] is False
    await driver.run("s1", "go on")
    assert "earlier call" not in driver.record("session/prompt")[-1]["text"] and "late" not in _noted(spec)


async def test_a_session_whose_closing_failed_is_taken_up_whole_in_a_new_process(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_CLOSE_FAILS="1")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    spec = make_spec(tmp_path / "a")
    await driver.started(spec)
    # Another session keeps the process it is in at work.
    await driver.started(make_spec(tmp_path / "b", "s2"))
    position = len(driver.events.events)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    # The agent did not let it go: opened again, it is taken up in a new process, with what was said.
    again = await driver.started(spec)
    assert again["resumed"] is True and driver.launches == 2


async def test_a_process_that_goes_while_a_stopped_turn_is_noted_is_told_gone_without_the_users_answer(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    asked, answered = asyncio.Event(), asyncio.Event()

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        asked.set()
        await answered.wait()
        return {"allow": True}

    driver = agent(HostCallbacks(budget=budget))
    note = driver.runtime._note_briefed
    writing = asyncio.Event()

    async def slow_note(session: Any) -> None:
        writing.set()
        await asyncio.sleep(0.5)
        await note(session)

    await driver.started(make_spec(tmp_path))
    driver.runtime._note_briefed = slow_note
    position = len(driver.events.events)
    # Stopped at the time limit; while it is written that it has its first message, and the user is asked for more, the process goes.
    await driver.runtime.prompt("s1", "!say on it\n!sleep 30", opening=True)
    # Both under way.
    await asyncio.wait_for(writing.wait(), 10)
    await asyncio.wait_for(asked.wait(), 10)
    driver.runtime._sessions["s1"].process.connection.kill()
    try:
        ended = await driver.events.wait_ended("s1", 5, start=position)
        assert ended["reason"] == "error"
    finally:
        answered.set()


async def test_a_session_given_up_is_not_taken_up_in_its_process_before_the_agent_let_it_go(tmp_path: Path, agent) -> None:
    # It closes a session it is told to, a while after.
    driver = agent(FAKE_ACP_CLOSE_SECONDS="1.5")
    note = driver.runtime._note
    calls: list[int] = []

    async def note_failing_the_second_time(session: Any) -> None:
        calls.append(1)
        if len(calls) == 2:
            raise OSError("the disk is full")
        await note(session)

    driver.runtime._note = note_failing_the_second_time
    spec = make_spec(tmp_path)
    assert (await driver.started(spec))["type"] == "started"
    await driver.runtime.shutdown()
    # Taken up, and given up part way: the agent is told to close it, and has not answered yet.
    assert (await driver.started(spec))["type"] == "error"
    given_up_in = driver.runtime._processes["shared"]
    # Opened again meanwhile: not in that process, where it is still there, and with what was said.
    again = await driver.started(spec)
    assert again["type"] == "started" and again["resumed"] is True
    # Once the agent let it go, the process it was given up in has nothing left to do: it ends.
    for _ in range(100):
        if given_up_in.connection.returncode is not None:
            break
        await asyncio.sleep(0.05)
    assert given_up_in.connection.returncode is not None


async def test_a_process_another_took_the_place_of_ends_with_its_last_session(tmp_path: Path, agent) -> None:
    driver = agent(FAKE_ACP_CLOSE_SECONDS="1.0")
    note = driver.runtime._note
    calls: list[int] = []

    async def note_failing_the_third_time(session: Any) -> None:
        calls.append(1)
        if len(calls) == 3:
            raise OSError("the disk is full")
        await note(session)

    driver.runtime._note = note_failing_the_third_time
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, other = make_spec(tmp_path / "a"), make_spec(tmp_path / "b", "s2")
    await driver.started(first)
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed")
    await driver.started(other)
    # Taken up and given up part way, while the other session is in the same process.
    assert (await driver.started(first))["type"] == "error"
    old = driver.runtime._processes["shared"]
    assert (await driver.started(first))["type"] == "started" and driver.launches == 2
    # The agent lets it go a while after; the other session is closed later still: the old process ends with it.
    await asyncio.sleep(1.5)
    position = len(driver.events.events)
    await driver.runtime.close("s2")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    for _ in range(100):
        if old.connection.returncode is not None:
            break
        await asyncio.sleep(0.05)
    assert old.connection.returncode is not None


async def test_an_answer_that_comes_after_the_process_went_is_for_nobody(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, answered = asyncio.Event(), asyncio.Event()
    questions: list[int] = []

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload["work"].get("standing"):
            return {"allow": True}
        questions.append(1)
        if len(questions) == 1:
            # The old session's question: answered (no more) only once it is gone and taken up anew.
            asked.set()
            await answered.wait()
            return {"stop": True}
        return {"allow": True}

    driver = agent(HostCallbacks(budget=budget))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "two")
    await asyncio.wait_for(asked.wait(), 10)
    driver.runtime._sessions["s1"].process.connection.kill()
    assert (await driver.events.wait_ended("s1", 5, start=position))["reason"] == "error"
    # Taken up anew, and at work, when the old answer comes.
    assert (await driver.started(spec))["resumed"] is True
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 1.5")
    await asyncio.sleep(0.5)
    answered.set()
    # The old session's answer stops nothing of the new one, nor sets the old one going.
    ended = await driver.events.wait_ended("s1", 10, start=position)
    assert ended["reason"] == "completed"
    await asyncio.sleep(0.5)
    assert [row["text"] for row in driver.record("session/prompt")] == ["one", "!sleep 1.5"]


async def test_nobody_is_asked_for_more_for_an_agent_that_went_while_it_was_being_stopped(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0.5)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 0)
    asked, budget = _budget([])
    # Slow to stop when told: it is still at its turn when it goes.
    driver = agent(HostCallbacks(budget=budget), FAKE_ACP_IGNORE_CANCEL="1")
    await driver.started(make_spec(tmp_path))
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!sleep 30", opening=True)
    # Told to stop at the limit (and not stopping yet).
    for _ in range(200):
        if driver.record("ignored-cancel"):
            break
        await asyncio.sleep(0.05)
    assert driver.record("ignored-cancel")
    driver.runtime._sessions["s1"].process.connection.kill()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"
    await asyncio.sleep(0.5)
    assert asked == []


async def test_what_a_turn_that_went_wrong_took_is_kept(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked, budget = _budget([])
    driver = agent(HostCallbacks(budget=budget))
    spec = make_spec(tmp_path)
    await driver.started(spec)
    await driver.run("s1", "one", opening=True)
    assert (await driver.run("s1", "!fail out of sorts"))["reason"] == "error"
    # Told before the end is: a session taken up for the same work goes on from it.
    assert [event["type"] for event in driver.events.events][-2:] == ["work", "ended"] and _took(driver.events)["messages"] == 2


async def test_what_is_said_as_the_end_of_a_failed_run_is_being_seen_to_is_not_sent(tmp_path: Path, agent, monkeypatch) -> None:
    """The run has gone wrong, and its end is not told yet: what the host sends then begins no other."""
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    _asked, budget = _budget([])
    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    # It is sent what came late with the turn that fails: that it is owed that still is written before the end is told.
    session = driver.runtime._sessions["s1"]
    session.stopped_upto = session.turn
    driver.runtime._on_late_result("s1", "note_lesson", "kept", session.turn)
    held, go_on = _next_note_held(monkeypatch)
    position = len(driver.events.events)
    try:
        await driver.runtime.prompt("s1", "!fail out of sorts")
        assert await asyncio.to_thread(held.wait, 10)
        await driver.runtime.steer("s1", "and one more thing")
    finally:
        go_on.set()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "error"
    await asyncio.sleep(0.1)
    assert [row["text"].splitlines()[-1] for row in driver.record("session/prompt")] == ["one", "!fail out of sorts"]
    # What the host sends once it was told begins one, as ever.
    await driver.run("s1", "go on")
    assert _late_then(driver.record("session/prompt")[-1]["text"], "go on")


async def test_a_command_an_agent_wraps_in_a_shell_is_asked_about_where_commands_are_allowed(tmp_path: Path) -> None:
    from nekopower.acp.permissions import CallFacts, requests_of
    from nekopower.host.permissions import PermissionGate, PermissionStore

    asked: list[str] = []

    async def ask(commission_id: str, question: Any) -> str:
        asked.append(question.category)
        return "deny"

    store = PermissionStore(tmp_path / "permissions.json")
    await store.set_mode("run_command", "allow")
    gate = PermissionGate(store, ask)

    async def ruled(raw_input: Any) -> list[Any]:
        facts = CallFacts(title="run", kind="execute", raw_input=raw_input)
        return [await gate.check_native("c", request["category"], detail=request) for request in requests_of(facts, str(tmp_path))]

    # Commands are allowed; one that deletes the home directory is asked about all the same, wrapped or not.
    for raw_input in ({"command": "/bin/zsh -lc 'rm -rf ~'"}, {"command": ["bash", "-lc", "rm -rf ~"]}):
        asked.clear()
        assert not any(decision.allow for decision in await ruled(raw_input)) and asked == ["run_command"]
    asked.clear()
    assert all(decision.allow for decision in await ruled({"command": ["bash", "-lc", "ls -la"]})) and asked == []


async def test_allowed_more_after_handing_over_once_it_is_at_work_again(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    monkeypatch.setattr(nekopower_settings, "ACP_TOOL_CALL_SECONDS", 0.3)
    # Refused more once (it hands over), then allowed more (a new round of the same commission).
    asked, budget = _budget([{"notice": "[From the host] Hand over now."}, None])

    async def note_lesson(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        await _outlasts_its_answer(driver, 0.7)
        return {"ok": True, "title": "kept"}

    driver = agent(HostCallbacks(budget=budget, note_lesson=note_lesson))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    await driver.run("s1", "two")
    lesson = {"title": "a", "content": "b", "category": "lesson", "confidence": "observed"}
    # At work again: a call that outlasts its answer has its result waited for and sent, as ever.
    ended = await driver.run("s1", f"!host note_lesson {json.dumps(lesson)}")
    assert ended["reason"] == "completed"
    assert driver.record("session/prompt")[-1]["text"].startswith("[From the host] The result of your earlier call of note_lesson")
    assert driver.events.of("notice") == []


async def test_a_standing_the_host_fails_to_give_after_a_stop_gives_no_old_count_either(tmp_path: Path, agent, monkeypatch) -> None:
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 60)
    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_SECONDS", 0)
    asked = 0
    held, answer = asyncio.Event(), asyncio.Event()

    async def budget(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal asked
        asked += 1
        if asked == 2:
            # The second commission's opening: the asking fails, once it was stopped.
            held.set()
            await answer.wait()
            raise RuntimeError("the ledger is locked")
        return {"allow": True} if asked == 1 else {"stop": True}

    driver = agent(HostCallbacks(budget=budget))
    await driver.started(make_spec(tmp_path))
    await driver.run("s1", "one", opening=True)
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "two", opening=True)
    await asyncio.wait_for(held.wait(), 10)
    await driver.runtime.abort("s1")
    answer.set()
    assert (await driver.events.wait_ended("s1", 10, start=position))["reason"] == "aborted"
    # What comes next is not let in on the count of the commission before: the host is asked again.
    assert (await driver.run("s1", "three"))["reason"] == "aborted"
    assert asked == 3 and [row["text"] for row in driver.record("session/prompt")] == ["one"]


async def test_a_call_of_the_hosts_tools_is_traced_to_the_code_it_is_made_from(tmp_path: Path, agent) -> None:
    """OpenCode tells of a piece of code, and calls the tools from there."""
    from nekopower.acp.permissions import CallFacts

    driver = agent()
    await driver.started(make_spec(tmp_path))
    given = {"partner": "codex", "description": "look", "prompt": "Look."}
    calls = driver.runtime._sessions["s1"].calls
    calls["read"] = CallFacts(name="read", raw_input={"path": "a.py"})
    calls["code"] = CallFacts(title="execute", raw_input={"code": "return await tools.host.hand_to_partner({partner: 'codex'})"})
    found = driver.runtime.call_in_flight
    # Any number may come from one piece of code; none of another tool, or of another service's.
    assert [found("s1", "hand_to_partner", given) for _ in range(2)] == ["code", "code"] and found("s1", "stop_partner", {}) is None
    calls["code"].raw_input = {"code": "tools.other.hand_to_partner({})"}
    assert found("s1", "hand_to_partner", given) is None
    # From which of two it came is not known.
    calls["code"].raw_input = calls["read"].raw_input = {"code": "tools['host'].hand_to_partner({})"}
    assert found("s1", "hand_to_partner", given) is None
