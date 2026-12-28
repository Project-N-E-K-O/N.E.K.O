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

"""A host whose commissions are worked on in one runtime, and what the agent in it was told (``test_untold_guards.py``).

The host and the drivers are the real ones. Behind the built-in runtime is a
scripted model, behind dsh's and the catalog's driver the fake agent of each,
a process of its own. ``outside`` is a session the user began in another
program and goes on with here: the catalog's driver again, by its own way in.

What an agent was told is read from the agent's side: the conversation its
model is sent (built in), the prompts it answered (the others). Nothing here
looks at how the host keeps what it has still to say.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host, scripted_runtime, wait_status, wait_until

BUILTIN, DSH, ACP, OUTSIDE = "builtin", "dsh", "acp", "outside"
# What the commission of a test is, to begin with; none of the words a test adds are in it.
WORK = "fix the footer of the shop site"
# As the leader of a project hands its commission over.
HAND_OVER = {"description": "fixes the pages", "brief": "Fix the footer only.", "preset": "worker"}


class Turn(str):
    """What the agent does with what it is told next.

    ``works`` (and ends with what it ``says``), ``reports`` (that it is done: ``says``; ``is_stuck``, that it is that; ``reports_early`` and ``is_stuck_early``, not built in: with its turn going on until ``let_end``), ``fails``, ``acts`` (and then fails), ``asks``,
    ``asks_with_a_tool`` (built in alone), ``asks_and_fails``, ``is_stuck_and_fails``, ``hands_over``, ``cannot_reach`` its service (ACP alone;
    it tries again by itself for a while, and then fails), ``goes_away`` (not built in: its process does), ``stops`` (ACP alone: by itself).

    ``held``: only once the test lets it go on (``World.let_go``); one that asks and fails asks before that.
    """

    held: bool
    says: str

    def __new__(cls, does: str, *, held: bool = False, says: str = "") -> "Turn":
        made = super().__new__(cls, does)
        made.held, made.says = held, says
        return made


def held(does: str = "works", **more: str) -> Turn:
    return Turn(does, held=True, **more)


QUESTIONS = {"questions": [{"id": "colour", "question": "Which colour?", "options": [{"label": "Red"}, {"label": "Green"}]}]}


class Model(ScriptedLLM):
    """The model of a built-in task agent: each request is a turn of the script; one that fails goes on failing."""

    def __init__(self, world: "World") -> None:
        super().__init__([])
        self._world = world

    async def astream(self, messages: list[dict[str, Any]], **overrides: Any):  # noqa: ANN201
        del overrides
        self.requests.append(copy.deepcopy(messages))
        turn = self._world.next_turn()
        if turn.held:
            await self._world.gate.wait()
        if turn in ("fails", "acts"):
            raise RuntimeError("the model went away")
        if turn == "asks":
            yield call("report", {"status": "waiting", "summary": "Which colour?"}, f"call-{len(self.requests)}")
            yield finish("tool_calls")
        elif turn in ("reports", "is_stuck"):
            status = "blocked" if turn == "is_stuck" else "ready"
            yield call("report", {"status": status, "summary": turn.says}, f"call-{len(self.requests)}")
            yield finish("tool_calls")
        elif turn == "asks_with_a_tool":
            yield call("ask_user_question", QUESTIONS, f"call-{len(self.requests)}")
            yield finish("tool_calls")
        elif turn == "hands_over":
            yield call("hand_over", HAND_OVER, f"call-{len(self.requests)}")
            yield finish("tool_calls")
        else:
            yield say(turn.says or "done with that")
            yield finish()


class World:
    def __init__(self, name: str, tmp_path: Path, monkeypatch: Any, **switches: str) -> None:
        self.name, self.tmp_path, self.monkeypatch = name, tmp_path, monkeypatch
        self.host: Any = None
        self.gate = asyncio.Event()
        self._hosts: list[Any] = []
        self._switches = switches
        self._script: list[Turn] = []
        self._gates = 0
        # Built in: the model of each session, by the session's id.
        self.models: dict[str, Model] = {}
        self.home = tmp_path / {DSH: "dsh-home"}.get(name, "fake-home")
        self._turns = tmp_path / "turns.json"
        self._outside_session = ""
        self._kind: Any = None
        if name in (ACP, OUTSIDE):
            self._kind = self._fake_kind()

    # -- the host ------------------------------------------------------------

    def _fake_kind(self) -> Any:
        from nekopower import runtime_drivers
        from nekopower.acp.catalog import Detect, Kind
        from tests.unit.nekopower.fake_kinds import FakeKind

        kind = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none", resume=True,
                    says_retrying=("codex", "error", "willRetry"))
        driver = FakeKind(
            kind, self.tmp_path, FAKE_ACP_STEPS="[]", FAKE_ACP_TURNS=str(self._turns), **self._switches,
        )
        self.home = driver.home
        shipped = runtime_drivers.shipped_drivers
        self.monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), driver))
        self.monkeypatch.setattr(driver.finder, "look", lambda **_more: (driver.found("fake"), None))
        return driver

    def _dsh_runtime(self, on_event: Any, callbacks: Any, _installation: Any) -> Any:
        from nekopower.dsh.driver import DshLaunch, DshRuntime

        def launch() -> DshLaunch:
            self.home.mkdir(parents=True, exist_ok=True)
            return DshLaunch(
                executable=Path(sys.executable), home=self.home, leading=(str(Path(__file__).with_name("fake_dsh.py")),),
                registry=self.tmp_path / "plugins.json",
            )

        return DshRuntime(on_event, callbacks, launch=launch, environment={
            **os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "FAKE_DSH_TURNS": str(self._turns), **self._switches,
        })

    async def open(self, **values: Any) -> Any:
        """Begin a host over the files there are: the first one, or the next after one that is gone."""
        from nekopower.host.conversation import RecentConversation
        from tests.unit.nekopower.test_host_dsh_wiring import Installation, model_with_an_address

        values.setdefault("runtime_factory", scripted_runtime(
            lambda spec: self.models.setdefault(spec.session_id, Model(self))
        ))
        self.host = make_host(
            self.tmp_path, None, task_agent_model=model_with_an_address, decision_llm=FakeDecisionLLM(),
            conversation=RecentConversation(),
            **({"dsh": Installation(), "dsh_runtime_factory": self._dsh_runtime} if self.name == DSH else {}),
            **values,
        )
        self._hosts.append(self.host)
        return self.host

    async def went_away(self, *, cleanly: bool) -> None:
        """The process of the host ends: ``cleanly`` as it is told to, or as it stands, with nothing more written."""
        if not cleanly:
            await self.host.ledger.close()
        await self.host.shutdown()

    async def aclose(self) -> None:
        self.gate.set()
        self._write_gate()
        self.let_end()
        for host in self._hosts:
            await host.shutdown()

    # -- the agent -----------------------------------------------------------

    def script(self, *turns: str) -> None:
        """What the agent does from its next turn on; once that is through, it does its work and ends each turn."""
        self._script = [turn if isinstance(turn, Turn) else Turn(turn) for turn in turns]
        if any(turn.held for turn in self._script):
            self._gates += 1
            self.gate = asyncio.Event()
        self._turns.write_text(json.dumps([self._steps(turn) for turn in self._script]), encoding="utf-8")

    def next_turn(self) -> Turn:
        if not self._script:
            return Turn("works")
        # (A model that is gone is gone for as often as it is asked: the runtime asks more than once.)
        return self._script[0] if self._script[0] in ("fails", "acts") else self._script.pop(0)

    def _steps(self, turn: Turn) -> list[str]:
        """A turn as the fake agents are given it. (Something is said first: what they are given is on record as opened then.)"""
        waits = [f"until {self._gate_file()}"] if turn.held else []
        asks = f"host report {json.dumps({'status': 'waiting', 'summary': 'Which colour?'})}"
        if turn == "asks_and_fails":
            return ["say on it", asks, *waits, "fail out of sorts"]
        if turn == "is_stuck_and_fails":
            return ["say on it", f"host report {json.dumps({'status': 'blocked', 'summary': turn.says})}", *waits, "fail out of sorts"]
        if turn == "cannot_reach":
            return [*waits, "offline 3", "fail offline"]
        if turn in ("reports_early", "is_stuck_early"):
            status = "ready" if turn == "reports_early" else "blocked"
            return ["say on it", *waits, f"host report {json.dumps({'status': status, 'summary': turn.says})}", f"until {self._late_file()}"]
        steps = [f"say {turn.says if turn == 'works' and turn.says else 'on it'}", *waits]
        if turn == "goes_away":
            return [*steps, "crash"]
        if turn == "stops":
            return [*steps, "stop"]
        if turn == "acts":
            steps.append(
                "tool read {}" if self.name == DSH else
                'update {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "mail", "status": "in_progress"}'
            )
        if turn in ("fails", "acts"):
            steps.append("fail out of sorts")
        if turn == "asks":
            steps.append(asks)
        if turn in ("reports", "is_stuck"):
            status = "blocked" if turn == "is_stuck" else "ready"
            steps.append(f"host report {json.dumps({'status': status, 'summary': turn.says})}")
        if turn == "hands_over":
            steps.append(f"host hand_over {json.dumps(HAND_OVER)}")
        return steps

    def _gate_file(self) -> Path:
        return self.tmp_path / f"gate-{self._gates}"

    def _late_file(self) -> Path:
        return self.tmp_path / f"gate-{self._gates}-late"

    def _write_gate(self) -> None:
        self._gate_file().touch()

    def let_end(self) -> None:
        """Let a turn that reported early end."""
        self._late_file().touch()

    def let_go(self) -> None:
        """Let a turn that is held go on, and every later one of the same script."""
        self.gate.set()
        self._write_gate()

    def let_go_to(self, *turns: str) -> None:
        """Let the turn that is held go on, with these to follow it: in place before it does, so that the next is one of them."""
        gate, file = self.gate, self._gate_file()
        self.script(*turns)
        gate.set()
        file.touch()

    def _record(self) -> list[dict[str, Any]]:
        file = self.home / "fake-record.jsonl"
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []

    def turns(self) -> int:
        """How many turns the agent was asked for so far, answered or not."""
        if self.name == BUILTIN:
            return sum(len(model.requests) for model in self.models.values())
        return sum(row["kind"] == "session/prompt" for row in self._record())

    async def at_turn(self, number: int) -> None:
        await wait_until(lambda: self.turns() >= number, timeout=30, what=f"the agent being at turn {number}")

    async def session_of(self, commission_id: str) -> str:
        """The session a commission is worked on in, by the id its agent has for it."""
        kept = await self.host.ledger.get_session((await self.host.ledger.get(commission_id)).session_id)
        if kept.runtime == BUILTIN:
            # (As a member is that a leader in dsh makes, unless new work goes there.)
            return str(kept.id)
        assert kept.runtime == DSH
        from nekopower.host.paths import DSH_SESSION_NAME

        return str(json.loads((Path(kept.session_dir) / DSH_SESSION_NAME).read_text(encoding="utf-8"))["session"])

    def heard(self, session: str = "") -> list[str]:
        """What the agent was told and has: each message as it got it, the first first; of one session where there are several.

        Built in, the conversation its model was last sent. Of the others, the
        prompts it did not answer with an error: of one it did, it is not known
        that it has it, and the host tells it once more (``acted``: but where it
        had begun to act on it).
        """
        if self.name == BUILTIN or session in self.models:
            (model,) = [self.models[session]] if session else self.models.values()
            return [text for text in map(text_of, model.requests[-1]) if text]
        told: list[tuple[str, str]] = []
        for row in self._record():
            if row["kind"] == "session/prompt":
                told.append((row["session"], row["text"]))
            elif row["kind"] == "prompt-failed" and not self.acted:
                told.remove(next(item for item in reversed(told) if item[0] == row["session"]))
        return [text for of, text in told if session in ("", of)]

    def last_session(self) -> str:
        """The session the agent was last given something in, by the id it has for it."""
        return next(row["session"] for row in reversed(self._record()) if row["kind"] == "session/prompt")

    # Whether a turn that failed had acted on what it was given.
    acted = False

    # -- a commission --------------------------------------------------------

    async def dispatch(self, text: str = WORK) -> str:
        """Hand work over to a session that is in this world's runtime; returns the commission's id."""
        if self.name == OUTSIDE:
            return await self.host.commission_in_session(await self._theirs(), text)
        if not await self.host.ledger.sessions_named("Shop site"):
            await self.host.open_session("Lan", "Shop site", runtime={ACP: "fake"}.get(self.name, self.name))
        receipt = await self.host.dispatch(text, lanlan_name="Lan", lang="en")
        assert receipt.kind == "accepted", receipt

        async def taken_in_hand() -> bool:
            return (await self.host.ledger.get(receipt.commission_id)).route == "task_agent"

        # (On record a moment before it is a task agent's: nothing is said to it until then.)
        await wait_until(taken_in_hand, what="the commission being a task agent's")
        return str(receipt.commission_id)

    async def dispatch_and_wait_for_a_child(self) -> str:
        """One whose run is over while a task agent it started is at work: it waits, and is not done."""
        self.script(held())
        commission_id = await self.dispatch()
        await self.at_turn(1)
        child, _made = await self.host.ledger.create(
            lanlan_name="Lan", title="read the pages", dispatch_text="read the pages", source="task_agent", route="task_agent",
            parent_id=commission_id, status="working",
        )
        self.child = child.id
        self.let_go()
        return commission_id

    # The task agent the commission started (``dispatch_and_wait_for_a_child``).
    child = ""

    async def child_is_done(self, commission_id: str, text: str = "") -> None:
        """It is over, and what it came to is handed on."""
        ended = await self.host.ledger.transition(self.child, "done", reason="it is done")
        await self.host.task_agents._tell_parent(ended.commission, "completed", text)

    async def _theirs(self) -> str:
        """The session the user began in the other program, which its agent has as well; as the host lists it."""
        if self._outside_session:
            return self._outside_session
        from tests.unit.nekopower.test_outside_sessions import Theirs, in_the_agent, listed

        work = self.tmp_path / "work"
        work.mkdir(exist_ok=True)
        theirs = Theirs()
        self.monkeypatch.setattr("nekopower.host.outside.WAYS", {"fake": ("", "")})
        self.monkeypatch.setattr(self.host.outside, "_ways_of", lambda _kind, _talks: theirs)
        theirs.put("theirs-1", "begin", workdir=str(work), title="Fix the shop")
        in_the_agent(self._kind, "theirs-1", work)

        async def whose() -> str:
            return "Lan"

        # (No page says whose it is to be: she is the one there is.)
        before = self.host.outside.before_work
        self.monkeypatch.setattr(self.host.outside, "before_work", lambda session, _whose: before(session, whose))
        self._outside_session = (await listed(self.host))["sessions"][0]["id"]
        return self._outside_session

    async def status(self, commission_id: str, *statuses: str) -> Any:
        found = await wait_status(self.host, commission_id, *statuses, timeout=30)
        if statuses == ("done",):
            await self.read_anew()
        return found

    async def read_anew(self) -> None:
        """What is still to be said is the same by the host's index and by the ledger that is of: thrown away and read again, it is as it was."""
        agents = self.host.task_agents
        await agents._write_settled()
        for commission in await self.host.ledger.select():
            kept = [(word.id, word.kind, word.text, word.tainted) for word in agents._untold.of(commission.id)]
            rows = await self.host.ledger.to_tell_waiting(commission.id)
            # (The place an answer is to have among them says nothing yet.)
            assert kept == [(row.id, row.kind, row.text, row.tainted) for row in rows if row.text is not None], commission.status

    async def released(self) -> None:
        """Every session is gone from its runtime, and what its end left to be done is through."""
        await wait_until(lambda: not self.host.task_agents.running, timeout=30, what="the session being released")

    async def at_rest(self, commission_id: str) -> None:
        """A run of it is over, and what its end means was acted on."""

        async def ended() -> bool:
            return any(event.type == "ended" for event in await self.host.ledger.events(commission_id))

        await wait_until(ended, timeout=30, what="its run being over")
        await self.host.task_agents.settle()

    async def failed(self, commission_id: str) -> None:
        await self.status(commission_id, "failed")
        await self.released()
        await self.read_anew()

    async def goes_on(self, commission_id: str, text: str = "go on") -> None:
        """The user says more to one that is stuck, and it gets through this time."""
        self.script()
        assert await self.host.tell(commission_id, text)
        await self.status(commission_id, "done")

    async def begins_anew(self, commission_id: str) -> None:
        """Nothing of what was said in the session is there any more: the agent has none of that id, or its record was removed, being old."""
        from nekopower.host.paths import ACP_SESSION_NAME, TRANSCRIPT_NAMES

        if self.name == ACP:
            shutil.rmtree(self.home / "fake-sessions")
        elif self.name == DSH:
            (self.home / "fake-sessions.json").unlink()
        else:
            session = await self.host.ledger.get_session((await self.host.ledger.get(commission_id)).session_id)
            for name in {*TRANSCRIPT_NAMES, ACP_SESSION_NAME}:
                (Path(session.session_dir) / name).unlink(missing_ok=True)
            await self.host.ledger.mark_session_cleared(session.id)

    def full(self) -> None:
        """Have every place taken: what is handed over from here on waits in the queue."""
        self.host.task_agents._max_concurrent = 0

    def room(self) -> None:
        self.host.task_agents._max_concurrent = 10
        self.host.task_agents.poke_queue()

    async def unsaid(self, commission_id: str) -> list[str]:
        """What a page shows the user of what they said that the task agent was not told: the same by the commission and by its journal."""
        told = [item["text"] for item in (await self.host.commission_detail(commission_id))["untold"]]
        session_id = (await self.host.ledger.get(commission_id)).session_id
        page = await self.host.journal.page(session_id, before=None, limit=200)
        # (An answer is shown with the question it is to.)
        assert [entry["answer"] if entry["type"] == "ask" else entry["text"] for entry in page["entries"] if entry.get("unsaid")] == told
        return told

    def refuses_next(self, command: str = "steer", *, times: int = 1) -> Callable[[], bool]:
        """Have the runtime turn away the next text (or ``times`` of them) it is sent by ``command``, as it does one it cannot take; returns whether it did."""
        (session,) = self.host.task_agents._sessions.values()
        runtime = self.host.task_agents._runtime_of(session)
        sends, refused = getattr(runtime, command), []

        async def once(session_id: str, text: str, *args: Any, serial: int | None = None, **more: Any) -> Any:
            if len(refused) >= times:
                return await sends(session_id, text, *args, serial=serial, **more)
            refused.append(text)
            getattr(runtime, "core", runtime)._reject(session_id, command, "it cannot take it now", serial)
            return None

        self.monkeypatch.setattr(runtime, command, once)
        return lambda: len(refused) >= times

    def given(self) -> list[tuple[str, str, bool, bool]]:
        """Every text the host gives the runtime from here on, as the runtime gets it: how, what, whether a person's, whether it opens a commission."""
        from nekopower.acp.driver import AcpRuntime
        from nekopower.runtime.core import InProcessRuntime

        seen: list[tuple[str, str, bool, bool]] = []
        of = InProcessRuntime if self.name == BUILTIN else AcpRuntime
        for command in ("prompt", "steer", "follow_up", "redirect"):
            sends = getattr(of, command)

            def noted(runtime: Any, session_id: str, text: str, *, _command: str = command, _sends: Any = sends, **how: Any) -> Any:
                seen.append((_command, text, how.get("human", True), how.get("opening", False)))
                return _sends(runtime, session_id, text, **how)

            self.monkeypatch.setattr(of, command, noted)
        return seen


def told_in(heard: list[str], *words: str) -> list[str]:
    """Which of these sentences are in what an agent heard, in that order, each as often as it is there."""
    return re.findall("|".join(map(re.escape, words)), "\n".join(heard))


def text_of(message: dict[str, Any]) -> str:
    """The words of a message a person or the host gave the model; empty for any other."""
    if message.get("role") != "user":
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "".join(str(part.get("text") or "") for part in content or [] if isinstance(part, dict))
