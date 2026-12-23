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

"""One session asking another a question (``ask_session``).

A copy of the other session's conversation is made and answers in a
commission under the one that asked; the answer comes back to the asker
framed, and the other session is not disturbed. What a session may ask is
counted with the notes it writes and on its own.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import pytest

from config.prompts import prompts_nekopower_sessions as words
from nekopower.host import call_audit
from nekopower.host.task_agents import ForkRefused
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, more, say, usage
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    scripted_runtime,
    wait_status,
    wait_until,
)

PHOTOS = "sort the photos"
BUILD = "check the build log"
QUESTION = "Which year folders did you make, and where?"


@pytest.fixture
async def hosts() -> Any:
    made: list[Any] = []
    yield made
    for host in made:
        await host.shutdown()


class _ByWhatWasSaid:
    """A session's model that answers from the script of what was said to it.

    The last thing said to the session (not what its model wrote, nor what
    tools gave back) that names one of the keys decides, the first key in
    ``scripts`` before the others: the message that opens a copy names the
    session that asks as well as the question.
    """

    def __init__(self, scripts: dict[str, ScriptedLLM]) -> None:
        self._scripts = scripts

    def _key(self, messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            if message.get("role") != "user":
                continue
            text = json.dumps(message.get("content"), ensure_ascii=False)
            for key in self._scripts:
                if key in text:
                    return key
        raise AssertionError(f"no script for a session asked: {messages[-1].get('content')!r}")

    async def astream(self, messages: list[dict[str, Any]], **overrides: Any):  # noqa: ANN201
        async for chunk in self._scripts[self._key(messages)].astream(messages, **overrides):
            yield chunk

    async def aclose(self) -> None:
        return None


def _host(hosts: list[Any], tmp_path: Path, scripts: dict[str, ScriptedLLM], **kwargs: Any) -> Any:
    kwargs.setdefault("task_agent_model", fake_model)
    kwargs.setdefault("decision_llm", FakeDecisionLLM())
    host = make_host(tmp_path, None, runtime_factory=scripted_runtime(lambda spec: _ByWhatWasSaid(scripts)), **kwargs)
    hosts.append(host)
    return host


async def _dispatch(host: Any, text: str) -> Any:
    return await host.dispatch(text, lanlan_name="Lan", lang="en")


def _rests(note: str = "look at the upload again") -> list[Any]:
    return [more("schedule_wake", {"delay_seconds": 3600, "note": note}), finish("tool_calls")]


def _photos() -> ScriptedLLM:
    """The photos are sorted, and the commission rests: it waits for an upload."""
    return ScriptedLLM([[say("Sorted 214 photos by year."), *_rests()], [say("Waiting for the upload."), finish()]])


async def _resting(host: Any, commission_id: str) -> bool:
    commission = await host.ledger.get(commission_id)
    return commission is not None and commission.resting


def _said(request: list[dict[str, Any]]) -> list[str]:
    return [str(message["content"]) for message in request if message.get("role") == "user"]


async def _at_rest(host: Any, scripts: dict[str, ScriptedLLM]) -> Any:
    """Dispatch the photos and wait until that commission rests: it is under way, with nobody at work on it."""
    photos = (await _dispatch(host, PHOTOS)).commission_id
    await wait_until(lambda: _resting(host, photos), what="the photos resting")
    await wait_until(lambda: photos not in host.task_agents._held_by.values(), what="the photos letting go")
    return await host.ledger.get(photos)


_REGISTERED = {
    "SESSION_ASKS_PER_HOUR": "session_asks_per_hour",
    "SESSION_MESSAGES_PER_HOUR": "session_messages_per_hour",
    "SESSION_ASK_MAX_REQUESTS": "session_ask_max_requests",
}


def _set_limit(monkeypatch: pytest.MonkeyPatch, setting: str, value: int) -> None:
    """Set a limit that may be raised for a while: the setting, and the default it is registered with."""
    from nekopower.host.governance_schema import LIMIT_REGISTRY

    key = _REGISTERED[setting]
    monkeypatch.setattr(f"config.nekopower_settings.{setting}", value)
    monkeypatch.setitem(LIMIT_REGISTRY, key, dataclasses.replace(LIMIT_REGISTRY[key], default=float(value)))


async def test_a_session_is_asked_a_question_that_a_copy_of_it_answers_and_it_is_not_disturbed(hosts, tmp_path):
    scripts = {
        # The copy's first: its opening message names the session that asks as well.
        QUESTION: ScriptedLLM([[say("2019, 2020 and 2021, under photos/sorted."), usage(1_200, 30), finish()]]),
        PHOTOS: _photos(),
        BUILD: ScriptedLLM(
            [
                [more("ask_session", {"session": "photos", "question": QUESTION}), finish("tool_calls")],
                [say("Asked; waiting for the answer."), finish()],
                [call("report", {"status": "ready", "summary": "the folders are 2019 to 2021"}), finish("tool_calls")],
            ]
        ),
    }
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    before = (Path((await host.ledger.get_session(photos.session_id)).session_dir) / "transcript.jsonl").read_bytes()
    # What the runtime is handed, and whether as the user's words.
    runtime = host.task_agents._runtimes.builtin()
    handed: list[tuple[str, bool]] = []
    for command in ("prompt", "steer"):

        def noting(original: Any) -> Any:
            async def send(session_id: str, text: str, **options: Any) -> Any:
                handed.append((text, options.get("human", True)))
                return await original(session_id, text, **options)

            return send

        setattr(runtime, command, noting(getattr(runtime, command)))
    requests_before = len(scripts[PHOTOS].requests)

    asker = (await _dispatch(host, BUILD)).commission_id
    done = await wait_status(host, asker, "done", "failed", "blocked")
    assert (done.status, done.result_summary) == ("done", "the folders are 2019 to 2021")

    # The question was answered in a commission under the one that asked, worked on in a copy.
    [child] = await host.ledger.select(parent_id=asker)
    assert (child.source, child.status, child.name) == ("ask", "done", "ask-1")
    assert child.title == 'Question to "photos"' and child.dispatch_text == QUESTION
    async def delivered():
        rows = await host.ledger.run(lambda db: call_audit.read_trace(db, asker, now=0))
        return any(row["target"] == "receive_answer" and row["status"] == "completed" for row in rows)

    await wait_until(delivered, what="the receiving runtime's confirmation to reach the ledger")
    rows = await host.ledger.run(lambda db: call_audit.read_trace(db, asker, now=0))
    child_brief, = [r for r in rows if r["commission_id"] == child.id and r["target"] == "space_brief"]
    assert child_brief["parent_call_id"] == child.id
    release, = [r for r in rows if r["target"] == "receive_answer"]
    assert (release["commission_id"], release["status"]) == (asker, "completed")
    copy = await host.ledger.get_session(child.session_id)
    assert (copy.kind, copy.forked_from, copy.workdir) == ("fork", photos.session_id, photos.workdir)
    # In the journal of the one that asked, who answers is on the step that asked.
    steps = (await host.journal.page(done.session_id, before=None, limit=50))["entries"]
    [step] = [entry for entry in steps if entry["type"] == "tool" and "child" in entry]
    assert (step["tool"], step["child"]["name"], step["child"]["session_id"]) == ("more_tools", copy.name, copy.id)

    # The copy begins as the other session's requests did, and is told who asks and what, framed.
    copied = scripts[QUESTION].requests[0]
    assert copied[0] == scripts[PHOTOS].requests[0][0]
    opening = _said(copied)[-1]
    assert opening.startswith('Another session asks you a question: "') and "at most 8 model requests" in opening
    assert f"\n    {QUESTION}\n" in opening + "\n"
    assert any("Sorted 214 photos by year." in str(message.get("content")) for message in copied)
    # Not as the user's words: the copy is given no goal on its account (see the runtime).

    # The answer reached the asker framed, named by the session that was asked.
    answered = _said(scripts[BUILD].requests[2])[-1]
    assert answered.startswith('[answer from "photos": completed]')
    assert "\n    2019, 2020 and 2021, under photos/sorted." in answered
    assert "that session itself was not told" in answered
    # Handed to the asker as no word of the user's: it entitles its run to nothing the user's
    # words would (setting a goal, say). So is the question handed to the copy.
    [answer_was_human] = [human for text, human in handed if text.startswith('[answer from "photos"')]
    [question_was_human] = [human for text, human in handed if text.startswith("Another session asks you a question")]
    assert answer_was_human is False and question_was_human is False

    # The other session is as it was: still resting, nothing said to it, its record untouched.
    assert (await host.ledger.get(photos.id)).resting
    assert len(scripts[PHOTOS].requests) == requests_before
    after = (Path((await host.ledger.get_session(photos.session_id)).session_dir) / "transcript.jsonl").read_bytes()
    assert after == before
    # On record, to be counted: a question, never handed over.
    asked = await host.ledger.run(
        lambda conn: [dict(row) for row in conn.execute("SELECT kind, status, to_session FROM messages")]
    )
    assert asked == [{"kind": "ask", "status": "delivered", "to_session": photos.session_id}]
    # What the copy used counts with it, with the commission that asked, and not with the other session.
    child = await host.ledger.get(child.id)
    assert (child.requests, child.tokens) == (1, 1_230)
    assert (await host.ledger.get(asker)).tokens >= 1_230
    assert (await host.ledger.get_session(photos.session_id)).tokens == (await host.ledger.get(photos.id)).tokens


async def test_the_copy_that_answers_has_nothing_that_writes_or_reaches_other_sessions(hosts, tmp_path, monkeypatch):
    specs: list[Any] = []
    scripts = {
        QUESTION: ScriptedLLM(
            [
                [
                    call("write", {"file_path": "notes.txt", "content": "x"}, "call-w"),
                    more("message_session", {"to": "photos", "message": "hi"}, "call-m", index=1),
                    more("ask_session", {"session": "photos", "question": "again?"}, "call-a", index=2),
                    finish("tool_calls"),
                ],
                [say("I can only read."), finish()],
            ]
        ),
        PHOTOS: _photos(),
        BUILD: ScriptedLLM(
            [
                [more("ask_session", {"session": "photos", "question": QUESTION}), finish("tool_calls")],
                [say("Waiting."), finish()],
                [call("report", {"status": "ready", "summary": "asked"}), finish("tool_calls")],
            ]
        ),
    }
    host = _host(hosts, tmp_path, scripts)
    spec_of = host.task_agents._spec

    async def noting(*args: Any, **kwargs: Any) -> Any:
        spec = await spec_of(*args, **kwargs)
        specs.append(spec)
        return spec

    monkeypatch.setattr(host.task_agents, "_spec", noting)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    requests_before = len(scripts[PHOTOS].requests)
    asker = (await _dispatch(host, BUILD)).commission_id
    await wait_status(host, asker, "done", "failed", "blocked")
    [child] = await host.ledger.select(parent_id=asker)
    [spec] = [item for item in specs if item.session_id == child.session_id]
    assert {"write", "edit", "subagent", "message_session", "schedule_wake", "ask_session"} <= set(spec.disabled_tools)
    # Nor what changes who works on a project. What finds and reads other sessions it keeps.
    assert "staff" in spec.disabled_tools and "more_tools" not in spec.disabled_tools
    assert spec.limits.max_turns == 8 and spec.top_level is False
    # Every other session is opened as before.
    assert all(item.limits.max_turns is None for item in specs if item.session_id != child.session_id)
    events = [event.payload for event in await host.ledger.events(child.id) if event.type == "tool_end"]
    assert all(event["is_error"] for event in events) and len(events) == 3
    assert not (Path(photos.workdir) / "notes.txt").exists()
    # Nothing reached the other session.
    assert len(scripts[PHOTOS].requests) == requests_before


async def test_a_copy_that_uses_up_its_requests_ends_and_the_asker_is_told(hosts, tmp_path, monkeypatch):
    _set_limit(monkeypatch, "SESSION_ASK_MAX_REQUESTS", 2)
    reading = [[call("glob", {"pattern": "*"}, f"call-{index}"), finish("tool_calls")] for index in range(5)]
    scripts = {
        QUESTION: ScriptedLLM(reading),
        PHOTOS: _photos(),
        BUILD: ScriptedLLM(
            [
                [more("ask_session", {"session": "photos", "question": QUESTION}), finish("tool_calls")],
                [say("Waiting."), finish()],
                [call("report", {"status": "blocked", "summary": "no answer"}), finish("tool_calls")],
            ]
        ),
    }
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = (await _dispatch(host, BUILD)).commission_id
    await wait_status(host, asker, "done", "failed", "blocked")
    [child] = await host.ledger.select(parent_id=asker)
    assert child.status in ("failed", "blocked", "done")
    # No more requests than it may make.
    assert len(scripts[QUESTION].requests) == 2
    told = _said(scripts[BUILD].requests[2])[-1]
    assert told.startswith('[answer from "photos": ')


def _held() -> tuple[asyncio.Event, ScriptedLLM]:
    """The build's model, whose first request is answered once the event is set: until then the build is at work."""
    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    return release, ScriptedLLM([[wait, say("Done."), finish()]])


async def _asker_at_work(host: Any, scripts: dict[str, ScriptedLLM]) -> Any:
    """A commission of the build that is at work and asks nothing by itself: the callback is called by the test."""
    asker = (await _dispatch(host, BUILD)).commission_id
    def ready() -> bool:
        session = host.task_agents._sessions.get(asker)
        return session is not None and session.ready

    await wait_until(ready, what="the build at work")
    return await wait_status(host, asker, "working")


def _ask(host: Any, asker: Any, session: str = "photos", question: str = QUESTION) -> Any:
    return host.task_agents._cb_session_ask(asker.session_id, {"session": session, "question": question})


async def test_a_question_finds_no_place_once_a_raise_of_the_places_runs_out(hosts, tmp_path, monkeypatch):
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    await host.brain.settle()
    await host.task_agents.settle()
    assert len(host.task_agents.running) == 1
    places = [2.0]

    async def effective(limit_key: str, scope_key: str = "global") -> float:
        return places[0] if limit_key == "task_agent_max_concurrent" else 10.0

    monkeypatch.setattr(host.governance, "effective_limit", effective)
    await host.task_agents._read_limit()
    assert host.task_agents.limit == 2
    # The raise runs out with nothing given a place since: the copy would be a second at work.
    places[0] = 1.0
    assert host.task_agents.limit == 2
    copies: list[str] = []
    fork = host.task_agents.fork_session

    async def copied(session_id: str, **kwargs: Any) -> Any:
        copies.append(session_id)
        return await fork(session_id, **kwargs)

    monkeypatch.setattr(host.task_agents, "fork_session", copied)
    with pytest.raises(RuntimeError, match="no task agent place is free"):
        await _ask(host, asker)
    # Refused before anything is copied for it.
    assert copies == []
    release.set()


async def test_what_cannot_be_asked_is_refused_with_what_to_do_instead(hosts, tmp_path, monkeypatch):
    from config import nekopower_settings

    release, held = _held()
    scripts = {
        PHOTOS: _photos(),
        BUILD: held,
        "paint the fence": ScriptedLLM([[call("report", {"status": "ready", "summary": "painted"}), finish("tool_calls")]]),
    }
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    fence = await wait_status(host, (await _dispatch(host, "paint the fence")).commission_id, "done")
    await host.ledger.update_session(fence.session_id, name="fence")
    asker = await _asker_at_work(host, scripts)
    refusals = words.ASK_REFUSALS

    async def refused(*args: Any, **kwargs: Any) -> str:
        with pytest.raises(RuntimeError) as raised:
            await _ask(host, asker, *args, **kwargs)
        return str(raised.value)

    # A task agent another one started asks nobody: the one that started it does.
    part, _created = await host.ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        parent_id=asker.id, name="part",
    )
    part, _session = await host.ledger.give_session(part.id, kind="child", name="build/part")
    with pytest.raises(RuntimeError) as raised:
        await host.task_agents._cb_session_ask(part.session_id, {"session": "photos", "question": QUESTION})
    assert str(raised.value) == refusals["from_child"]
    # Itself; nobody of that name; a session with nothing under way.
    assert await refused((await host.ledger.get_session(asker.session_id)).name) == refusals["self"]
    assert "No session is called" in await refused("nobody")
    assert await refused("fence") == refusals["not_at_work"].format(name="fence")
    # Too long a question.
    long = " ".join(["word"] * (nekopower_settings.SESSION_MESSAGE_MAX_TOKENS + 10))
    assert (await refused("photos", long)).startswith("Not asked: the question is ")
    # A session of dsh; a session whose record was removed; one that is a copy or a helper.
    await host.ledger.update_session(photos.session_id, runtime="dsh")
    assert await refused("photos") == refusals["dsh"].format(name="photos")
    await host.ledger.update_session(photos.session_id, runtime="builtin", status="cleared")
    assert await refused("photos") == refusals["cleared"].format(name="photos")
    def kind_of(kind: str) -> Any:
        return host.ledger.run(
            lambda conn: conn.execute("UPDATE sessions SET kind = ? WHERE id = ?", (kind, photos.session_id))
        )

    await host.ledger.update_session(photos.session_id, status="closed")
    await kind_of("fork")
    assert await refused("photos") == refusals["child"].format(name="photos")
    # Nor is a copy written to: it answers one question and takes no notes.
    with pytest.raises(RuntimeError) as raised:
        await host.task_agents._cb_session_send(asker.session_id, {"to": "photos", "message": "hi"})
    assert str(raised.value) == words.MESSAGE_REFUSALS["fork"].format(name="photos")
    await kind_of("single")
    # A copy that cannot be made: said why.
    async def no_copy(session_id: str, **kwargs: Any) -> Any:
        raise ForkRefused("the runtime did not answer")

    monkeypatch.setattr(host.task_agents, "fork_session", no_copy)
    assert await refused("photos") == refusals["no_copy"].format(name="photos", reason="the runtime did not answer")
    # Switched off.
    monkeypatch.setattr(host.task_agents, "available", lambda session=None: _answer((False, "off")))
    assert await refused("photos") == refusals["switched_off"]
    monkeypatch.undo()
    # Nor where the user forbade reading outside the working directory: the copy answers from
    # the other session's record, which ``read_session`` would not read either.
    from nekopower.host.permissions import DENIED_BY_SETTINGS

    await host.permission_store.set_mode("outside_read", "deny")
    copies = len(await host.ledger.find_sessions(kind="fork"))
    assert await refused("photos") == DENIED_BY_SETTINGS
    assert len(await host.ledger.find_sessions(kind="fork")) == copies
    release.set()


async def _answer(value: Any) -> Any:
    return value


def test_a_session_asks_ten_questions_an_hour_and_writes_twenty_notes_counted_apart():
    # As the owner set them (2026-11-21).
    from config import nekopower_settings as settings

    assert (settings.SESSION_ASKS_PER_HOUR, settings.SESSION_MESSAGES_PER_HOUR) == (10, 20)


def _hourly_caps(monkeypatch: pytest.MonkeyPatch, *, asks: int, notes: int) -> None:
    """Set what a session may ask and write within the hour."""
    _set_limit(monkeypatch, "SESSION_ASKS_PER_HOUR", asks)
    _set_limit(monkeypatch, "SESSION_MESSAGES_PER_HOUR", notes)


def _in_two_hours(host: Any) -> None:
    """Move the clock of governance two hours on: a raise granted for an hour has run out."""
    later = time.time() + 2 * 3600.0
    host.governance._clock = lambda: later


async def _fence_and_photos(host: Any, scripts: dict[str, ScriptedLLM]) -> Any:
    """The photos and the fence resting, named so, and a commission of the build at work that asks or writes."""
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    fence = (await _dispatch(host, "paint the fence")).commission_id
    await wait_until(lambda: _resting(host, fence), what="the fence resting")
    await host.ledger.update_session((await host.ledger.get(fence)).session_id, name="fence")
    return await _asker_at_work(host, scripts)


async def test_a_raise_of_the_hourly_questions_lets_more_be_asked_until_it_runs_out(hosts, tmp_path, monkeypatch):
    _hourly_caps(monkeypatch, asks=1, notes=20)
    release, held = _held()
    scripts = {
        QUESTION: ScriptedLLM([[say("An answer."), finish()]] * 3),
        PHOTOS: _photos(),
        BUILD: held,
        "paint the fence": ScriptedLLM([[say("Painting."), *_rests()]]),
    }
    host = _host(hosts, tmp_path, scripts, max_task_agents=6)
    asker = await _fence_and_photos(host, scripts)

    assert (await _ask(host, asker))["message"].startswith('Asked "photos"')
    with pytest.raises(RuntimeError, match="has asked 1 questions within the hour"):
        await _ask(host, asker, "fence")
    await host.governance.apply_limit_bonus(
        limit_key="session_asks_per_hour", delta=1.0, duration_hours=1.0, reason="a busy afternoon"
    )
    assert (await _ask(host, asker, "fence"))["message"].startswith('Asked "fence"')
    with pytest.raises(RuntimeError, match="has asked 2 questions within the hour"):
        await _ask(host, asker, "fence")
    # The raise has run out: what was set holds again.
    _in_two_hours(host)
    with pytest.raises(RuntimeError, match="has asked 1 questions within the hour"):
        await _ask(host, asker, "fence")
    release.set()


async def test_a_raise_of_the_hourly_notes_lets_more_be_written_until_it_runs_out(hosts, tmp_path, monkeypatch):
    _hourly_caps(monkeypatch, asks=10, notes=2)
    monkeypatch.setattr("config.nekopower_settings.SESSION_MESSAGE_TARGET_INTERVAL_SECONDS", 0.0)
    release, held = _held()
    scripts = {
        PHOTOS: _photos(),
        BUILD: held,
        "paint the fence": ScriptedLLM([[say("Painting."), *_rests()]]),
    }
    host = _host(hosts, tmp_path, scripts, max_task_agents=6)
    asker = await _fence_and_photos(host, scripts)

    def send(said: str) -> Any:
        return host.task_agents._cb_session_send(asker.session_id, {"to": "fence", "message": said})

    for said in ("the build is green", "and deployed"):
        await send(said)
    with pytest.raises(RuntimeError, match="has written 2 notes within the hour"):
        await send("and tagged")
    await host.governance.apply_limit_bonus(
        limit_key="session_messages_per_hour", delta=1.0, duration_hours=1.0, reason="a busy afternoon"
    )
    await send("and tagged")
    with pytest.raises(RuntimeError, match="has written 3 notes within the hour"):
        await send("and announced")
    # The raise has run out: what was set holds again.
    _in_two_hours(host)
    with pytest.raises(RuntimeError, match="has written 2 notes within the hour"):
        await send("and announced")
    release.set()


async def test_a_raise_of_the_requests_of_a_copy_that_answers_holds_for_what_is_asked_until_it_runs_out(
    hosts, tmp_path, monkeypatch
):
    _set_limit(monkeypatch, "SESSION_ASK_MAX_REQUESTS", 2)
    release, held = _held()
    scripts = {
        QUESTION: ScriptedLLM([[say("An answer."), finish()]] * 2),
        PHOTOS: _photos(),
        BUILD: held,
        "paint the fence": ScriptedLLM([[say("Painting."), *_rests()]]),
    }
    host = _host(hosts, tmp_path, scripts, max_task_agents=6)
    specs: list[Any] = []
    spec_of = host.task_agents._spec

    async def noting(*args: Any, **kwargs: Any) -> Any:
        spec = await spec_of(*args, **kwargs)
        specs.append(spec)
        return spec

    monkeypatch.setattr(host.task_agents, "_spec", noting)
    asker = await _fence_and_photos(host, scripts)
    fork = host.task_agents.fork_session

    async def copied_as_the_raise_runs_out(session_id: str, **kwargs: Any) -> Any:
        copy = await fork(session_id, **kwargs)
        _in_two_hours(host)
        return copy

    monkeypatch.setattr(host.task_agents, "fork_session", copied_as_the_raise_runs_out)
    await host.governance.apply_limit_bonus(
        limit_key="session_ask_max_requests", delta=1.0, duration_hours=1.0, reason="a long question"
    )
    # Raised when it is asked: the copy keeps the raise, though it runs out while the copy is made.
    assert (await _ask(host, asker))["message"].startswith('Asked "photos"')
    # The raise has run out: the next copy makes no more requests than was set.
    assert (await _ask(host, asker, "fence"))["message"].startswith('Asked "fence"')

    async def most_requests() -> dict[str, Any]:
        copies = {child.name: child.session_id for child in await host.ledger.select(parent_id=asker.id)}
        return {
            name: spec.limits.max_turns
            for name, session_id in copies.items()
            for spec in specs
            if spec.session_id == session_id
        }

    async def both_opened() -> bool:
        return len(await most_requests()) == 2

    await wait_until(both_opened, what="both copies opened")
    assert await most_requests() == {"ask-1": 3, "ask-2": 2}
    release.set()


async def test_the_session_caps_are_listed_with_the_limits_that_may_be_raised(hosts, tmp_path):
    host = _host(hosts, tmp_path, {})
    snapshot = await host.governance.get_limit_snapshot("global")
    listed = {entry["key"]: entry for entry in snapshot["limits"]}
    assert listed["session_messages_per_hour"]["effective"] == 20.0
    assert listed["session_asks_per_hour"]["effective"] == 10.0
    assert listed["session_ask_max_requests"]["effective"] == 8.0


async def test_a_raise_asked_for_under_a_channel_is_kept_under_global_where_the_session_caps_read_it(hosts, tmp_path):
    host = _host(hosts, tmp_path, {})
    governance = host.governance
    # What the messenger cat asks for without a scope is put under its channel.
    asked = await governance.request_limit_raise(
        limit_key="session_asks_per_hour",
        delta=5.0,
        scope_key="Lan:ext_qq_group:12345",
        reason="a busy afternoon",
        requester_channel_slug="Lan:ext_qq_group:12345",
    )
    assert asked["target_scope"] == "global"
    await governance.resolve_approval_desktop(asked["id"], "once")
    assert await host.task_agents._governed_count_limit("session_asks_per_hour", 10) == 15
    # Granted from the desk under a channel as well.
    await governance.apply_limit_bonus(
        limit_key="session_messages_per_hour", delta=4.0, scope_key="Lan:ext_qq_group:12345", duration_hours=1.0
    )
    assert await host.task_agents._governed_count_limit("session_messages_per_hour", 20) == 24
    # Asked for at the desk without a typed turn: the card is for global, as it will be granted.
    carded = await governance.execute_desktop_governance(
        lanlan_name="Lan",
        action_kind="limit_raise",
        payload={"limit_key": "session_ask_max_requests", "delta": 2.0, "scope_key": "Lan:ext_qq_group:12345"},
        target_scope="Lan:ext_qq_group:12345",
    )
    assert carded["requires_approval"] and carded["approval"]["target_scope"] == "global"
    assert carded["approval"]["payload"]["scope_key"] == "global"
    # One kept under the channel before (it was never read) is not shown as if it counted.
    now = time.time()
    await host.ledger.run(
        lambda conn: conn.execute(
            "INSERT INTO limit_bonuses (limit_key, scope_key, delta, reason, approval_id, evidence_ref, "
            "granted_by, created_at, expires_at) VALUES (?, ?, ?, '', '', '', 'desktop_ui', ?, ?)",
            ("session_asks_per_hour", "Lan:ext_qq_group:12345", 7.0, now, now + 3600.0),
        )
    )
    assert await host.task_agents._governed_count_limit("session_asks_per_hour", 10) == 15
    # The channel's view shows what holds, no more.
    channel = {entry["key"]: entry for entry in (await governance.get_limit_snapshot("Lan:ext_qq_group:12345"))["limits"]}
    assert channel["session_asks_per_hour"]["effective"] == 15.0
    assert channel["session_messages_per_hour"]["effective"] == 24.0


async def test_the_session_caps_hold_when_governance_cannot_be_read(hosts, tmp_path, monkeypatch):
    host = _host(hosts, tmp_path, {})

    async def broken(*_args: Any, **_kwargs: Any) -> float:
        raise RuntimeError("the ledger is locked")

    monkeypatch.setattr(host.governance, "effective_limit", broken)
    assert await host.task_agents._governed_count_limit("session_asks_per_hour", 10) == 10
    assert await host.task_agents._governed_count_limit("session_messages_per_hour", 20) == 20


async def test_a_session_asks_no_more_than_so_many_questions_an_hour_counted_apart_from_its_notes(hosts, tmp_path, monkeypatch):
    _hourly_caps(monkeypatch, asks=2, notes=3)
    monkeypatch.setattr("config.nekopower_settings.SESSION_MESSAGE_TARGET_INTERVAL_SECONDS", 0.0)
    release, held = _held()
    scripts = {
        QUESTION: ScriptedLLM([[say("An answer."), finish()]] * 4),
        PHOTOS: _photos(),
        BUILD: held,
        "paint the fence": ScriptedLLM([[say("Painting."), *_rests()]]),
    }
    host = _host(hosts, tmp_path, scripts, max_task_agents=6)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    fence = (await _dispatch(host, "paint the fence")).commission_id
    await wait_until(lambda: _resting(host, fence), what="the fence resting")
    await host.ledger.update_session((await host.ledger.get(fence)).session_id, name="fence")
    asker = await _asker_at_work(host, scripts)

    forks: list[str] = []
    fork = host.task_agents.fork_session

    async def counted(session_id: str, **kwargs: Any) -> Any:
        forks.append(session_id)
        if len(forks) == 1:
            raise ForkRefused("not made in this test")
        return await fork(session_id, **kwargs)

    monkeypatch.setattr(host.task_agents, "fork_session", counted)
    # One that is not asked after all (no copy could be made) counts for nothing.
    with pytest.raises(RuntimeError, match="no copy"):
        await _ask(host, asker)
    assert (await _ask(host, asker))["message"].startswith('Asked "photos"')
    assert (await _ask(host, asker, "fence"))["message"].startswith('Asked "fence"')
    # Two questions within the hour: the third is not asked, and no copy is made for it.
    with pytest.raises(RuntimeError) as raised:
        await _ask(host, asker, "fence")
    assert str(raised.value).startswith("Not asked: this session has asked 2 questions within the hour.")
    assert len(forks) == 3
    # The questions are counted apart from the notes: all three of the hour still go, and only then
    # is one refused, told of the notes alone.
    for said in ("the build is green", "and deployed", "and tagged"):
        await host.task_agents._cb_session_send(asker.session_id, {"to": "fence", "message": said})
    with pytest.raises(RuntimeError) as raised:
        await host.task_agents._cb_session_send(asker.session_id, {"to": "fence", "message": "and announced"})
    assert str(raised.value).startswith("Not sent: this session has written 3 notes within the hour. The next")
    release.set()


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def ledger(tmp_path: Any) -> Any:
    from nekopower.host.ledger import Ledger

    clock = _Clock()
    book = Ledger(tmp_path / "nekopower" / "ledger.db", clock=clock)
    book.clock = clock  # type: ignore[attr-defined]
    yield book
    await book.close()


async def _at_work(ledger: Any, title: str) -> Any:
    commission, _created = await ledger.create(
        lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent"
    )
    commission, _session = await ledger.give_session(commission.id, kind="single", name=title)
    await ledger.transition(commission.id, "working")
    return await ledger.get(commission.id)


def _asking(ledger: Any, asker: Any, target: Any, body: str = "which port?", **limits: Any) -> Any:
    values = {"asks_per_hour": 2, **limits}
    return ledger.ask_add(
        from_session=asker.session_id, from_commission=asker.id, to_session=target.session_id, body=body, **values
    )


async def test_a_question_is_on_record_as_delivered_and_nothing_hands_it_over(ledger):
    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")

    asked, refusal, wait = await _asking(ledger, asker, target)

    assert (refusal, wait) == ("", 0.0)
    assert (asked.kind, asked.status, asked.delivered_at, asked.from_commission) == ("ask", "delivered", 1000.0, asker.id)
    assert await ledger.wakes_pending(session_id=target.session_id) == []
    assert [event.type for event in await ledger.events(asker.id)][-1] == "session_asked"


def _noting(ledger: Any, asker: Any, target: Any, body: str) -> Any:
    from nekopower.host.ledger import MessageLimits

    return ledger.message_add(
        from_session=asker.session_id, from_commission=asker.id, to_session=target.session_id, body=body,
        depth=1, notify_when_done=False, notice_after=3600.0,
        limits=MessageLimits(target_interval=0.0, per_hour=3, queue_max=10, dedup_seconds=0.0),
    )


async def test_what_a_session_may_ask_is_counted_by_the_hour_apart_from_its_notes(ledger):
    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")

    for _ in range(2):
        assert (await _asking(ledger, asker, target))[1] == ""
    ledger.clock.now += 600
    # A third question within the hour is not asked: ``wait`` is until the first is an hour old.
    assert await _asking(ledger, asker, target) == (None, "too_many_asks", 3000.0)
    # The questions take none of the notes: the three of the hour all go, and a fourth does not.
    for body in ("one", "two", "three"):
        assert (await _noting(ledger, asker, target, body))[1] == ""
    assert await _noting(ledger, asker, target, "four") == (None, "too_many", 3600.0)
    # Once the first question is more than an hour old, it may ask again, with the notes of the
    # hour used up; and the notes stay used up until they are an hour old.
    ledger.clock.now += 3001
    assert (await _asking(ledger, asker, target))[1] == ""
    assert (await _noting(ledger, asker, target, "five"))[1] == "too_many"


async def test_a_session_whose_notes_for_the_hour_are_used_up_may_still_ask(ledger):
    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")

    for body in ("one", "two", "three"):
        assert (await _noting(ledger, asker, target, body))[1] == ""
    assert (await _noting(ledger, asker, target, "four"))[1] == "too_many"
    # The notes take none of the questions: both of the hour are asked, and the third is refused
    # for the questions, not the notes.
    for _ in range(2):
        assert (await _asking(ledger, asker, target))[1] == ""
    assert (await _asking(ledger, asker, target))[1] == "too_many_asks"


async def test_a_question_that_was_not_asked_after_all_counts_for_nothing(ledger):
    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")
    first, _refusal, _wait = await _asking(ledger, asker, target)
    await ledger.message_void(first.id, "not asked after all")
    # Two may be asked in the hour: the one that was not asked leaves both.
    assert (await _asking(ledger, asker, target))[1] == ""
    assert (await _asking(ledger, asker, target))[1] == ""
    assert (await _asking(ledger, asker, target))[1] == "too_many_asks"
    assert (await ledger.message_get(first.id)).status == "void"


async def test_a_commission_that_is_over_asks_nothing(ledger):
    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")
    await ledger.transition(asker.id, "done")

    assert await _asking(ledger, asker, target) == (None, "over", 0.0)
    rows = await ledger.run(lambda conn: conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    assert rows == 0


async def test_an_asker_stopped_while_the_copy_is_made_has_nothing_started_for_it(hosts, tmp_path, monkeypatch):
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    fork = host.task_agents.fork_session

    async def stopped_meanwhile(session_id: str, **kwargs: Any) -> Any:
        copy = await fork(session_id, **kwargs)
        await host.ledger.transition(asker.id, "cancelled", reason="stopped by the user")
        return copy

    monkeypatch.setattr(host.task_agents, "fork_session", stopped_meanwhile)
    with pytest.raises(RuntimeError) as raised:
        await _ask(host, asker)
    assert str(raised.value) == words.ASK_REFUSALS["over"]
    [child] = await host.ledger.select(parent_id=asker.id)
    assert (child.status, child.source) == ("cancelled", "ask")
    assert child.id not in host.task_agents._sessions and scripts[QUESTION].requests == []
    # Nor is the copy made for it kept.
    copy = await host.ledger.get_session(child.session_id)
    assert copy.status == "cleared" and not Path(copy.session_dir).exists()
    release.set()


async def test_a_question_whose_asker_is_cancelled_while_it_is_filed_is_answered_all_the_same(hosts, tmp_path):
    # A tool call of dsh that is given up cancels the callback. The question is filed, given
    # the copy and handed over all the same: left queued, nobody would start it, and the asker
    # would wait for its answer for ever.
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    append, entered, go_on = host.ledger.append_event, asyncio.Event(), asyncio.Event()

    async def slow(commission_id: str, kind: str, payload: Any = None) -> Any:
        if kind == "subagent_started":
            entered.set()
            await go_on.wait()
        return await append(commission_id, kind, payload)

    host.ledger.append_event = slow  # type: ignore[method-assign]
    told = _steered_into(host, asker.id)
    asking = asyncio.ensure_future(host.task_agents._callbacks().call(
        asker.session_id, "session_ask", {"session": "photos", "question": QUESTION},
    ))
    await asyncio.wait_for(entered.wait(), 5)
    asking.cancel()
    try:
        done, _ = await asyncio.wait([asking], timeout=5)
        assert done and asking.cancelled(), "the ACP waiter did not cancel independently"
    finally:
        go_on.set()
    await wait_until(lambda: _children_of(host, asker.id), what="the question being filed")
    [child] = await host.ledger.select(parent_id=asker.id)
    child = await wait_status(host, child.id, "done", "failed", "cancelled", "blocked")
    assert child.status == "done" and child.session_id
    host.ledger.append_event = append  # type: ignore[method-assign]
    # And the answer reached the asker.
    await wait_until(lambda: any("An answer." in text for text in told), what="the answer reaching the asker")
    assert sum('[answer from "photos": completed]' in text for text in told) == 1
    release.set()


async def test_a_question_that_cannot_be_handed_over_is_ended_and_not_left_waiting(hosts, tmp_path):
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    append = host.ledger.append_event

    async def failing(commission_id: str, kind: str, payload: Any = None) -> Any:
        if kind == "subagent_started":
            raise OSError("the disk is full")
        return await append(commission_id, kind, payload)

    host.ledger.append_event = failing  # type: ignore[method-assign]
    told = _steered_into(host, asker.id)
    with pytest.raises(OSError):
        await _ask(host, asker)
    host.ledger.append_event = append  # type: ignore[method-assign]
    [child] = await host.ledger.select(parent_id=asker.id)
    assert (child.status, child.status_reason) == (
        "failed",
        "the question could not be handed to the copy that was to answer it",
    )
    assert scripts[QUESTION].requests == []
    # The asker is told, as of any task agent of its that ends: one that ended its turn to wait
    # for the answer is not left waiting.
    await wait_until(lambda: told, what="the asker being told")
    [text] = told
    assert text.startswith('[answer from "photos": failed]') and "could not be handed to the copy" in text
    # Nor is the copy made for it kept: nothing will be said in it.
    copy = await host.ledger.get_session(child.session_id)
    assert copy.status == "cleared" and not Path(copy.session_dir).exists()
    release.set()


def _steered_into(host: Any, commission_id: str) -> list[str]:
    """Note what is steered into a commission's session from now on."""
    session = host.task_agents._sessions[commission_id]
    steer = session.runtime.steer
    told: list[str] = []

    async def steering(session_id: str, text: str, **options: Any) -> Any:
        if session_id == session.session_id:
            told.append(text)
        return await steer(session_id, text, **options)

    session.runtime.steer = steering
    return told


async def _children_of(host: Any, commission_id: str) -> bool:
    return bool(await host.ledger.select(parent_id=commission_id))


@pytest.mark.parametrize("revoke", [None, "while_starting", "after_loan"])
async def test_an_answer_that_takes_its_asker_up_again_is_handed_over_as_no_word_of_the_users(hosts, tmp_path, revoke):
    deny = revoke is not None
    # The asker's session was closed while it waited (an idle runtime closes idle sessions):
    # the answer takes it up again, and opens its next turn as no word of the user's either.
    from nekopower.host.task_agents import _Unsaid

    scripts = {PHOTOS: _photos()}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await wait_until(lambda: photos.id not in host.task_agents._sessions, what="its session closing")
    runtime = host.task_agents._runtimes.builtin()
    handed: list[tuple[str, bool]] = []
    prompt = runtime.prompt

    async def noting(session_id: str, text: str, **options: Any) -> Any:
        handed.append((text, options.get("human", True)))
        return await prompt(session_id, text, **options)

    runtime.prompt = noting
    answer = _Unsaid('[answer from "build": completed] It is under dist/.', photos.id)
    if revoke == "while_starting":
        # The answer is already queued when the receiving runtime starts.
        start = runtime.start

        async def revoke_while_starting(spec):
            await host.permission_store.set_mode("outside_read", "deny")
            await start(spec)

        runtime.start = revoke_while_starting
    elif revoke == "after_loan":
        check = host.permissions.check

        async def revoke_after_loan(owner, category, **kwargs):
            decision = await check(owner, category, **kwargs)
            if getattr(kwargs.get("scope"), "resource", None) == "receive_answer":
                assert decision.allow and host.permissions.grant_active(decision.grant_id)
                await host.permission_store.set_mode("outside_read", "deny")
            return decision

        host.permissions.check = revoke_after_loan
    assert await host.task_agents._wake_working(photos.id, answer, reason="an answer takes it up again") is True
    await wait_until(lambda: handed, what="it being taken up again")
    [(text, human)] = handed
    assert (answer in text) is not deny
    assert ("It is under dist/." in text) is not deny
    assert ("permission denied" in text) is deny
    assert human is False
    async def recorded():
        rows = await host.ledger.run(lambda db: call_audit.read_trace(db, photos.id, now=0))
        return any(r["target"] == "receive_answer" and r["status"] == ("denied" if deny else "completed") for r in rows)
    await wait_until(recorded, what="the answer delivery to be on record")


@pytest.mark.parametrize("changes", [1, 2])
async def test_opening_answer_rechecks_the_run_after_peer_input(hosts, tmp_path, monkeypatch, changes):
    from nekopower.host.task_agents import _Unsaid

    scripts = {PHOTOS: _photos()}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await wait_until(lambda: photos.id not in host.task_agents._sessions, what="the first session closing")
    runtime = host.task_agents._runtimes.builtin()
    prompt, check, get = runtime.prompt, host.permissions.check, host.ledger.get
    delivered = []
    change_at_next_read = False
    changed = 0

    async def capture_prompt(session_id, text, **options):
        delivered.append(text)
        return await prompt(session_id, text, **options)

    async def mark_answer_loan(owner, category, **kwargs):
        nonlocal change_at_next_read
        decision = await check(owner, category, **kwargs)
        if getattr(kwargs.get("scope"), "resource", None) == "receive_answer":
            assert decision.allow
            change_at_next_read = changed < changes
        return decision

    async def get_after_peer_input(owner):
        nonlocal changed, change_at_next_read
        if owner == photos.id and change_at_next_read:
            change_at_next_read = False
            changed += 1
            host.permissions.received_external_input(owner)
        return await get(owner)

    monkeypatch.setattr(host.permissions, "check", mark_answer_loan)
    monkeypatch.setattr(host.ledger, "get", get_after_peer_input)
    monkeypatch.setattr(runtime, "prompt", capture_prompt)
    answer = _Unsaid("the private answer", photos.id)
    assert await host.task_agents._wake_working(photos.id, answer, reason="answer delivered")
    await wait_until(lambda: delivered, what="the opening prompt")
    assert changed == changes
    [text] = delivered
    assert (answer in text) == (changes == 1)
    assert ("could not be authorized for delivery" in text) == (changes == 2)
    assert "permission denied" not in text

    async def settled():
        rows = await host.ledger.run(lambda db: call_audit.read_trace(db, photos.id, now=0))
        states = [row["status"] for row in rows if row["target"] == "receive_answer"]
        return sorted(states) == ["cancelled", "completed" if changes == 1 else "cancelled"]

    await wait_until(settled, what="both answer attempts settling")


@pytest.mark.parametrize("change", ["next_run", "closing", "ended"])
async def test_delayed_answer_follows_its_still_working_commission(hosts, tmp_path, monkeypatch, change):
    wait_model, model = _held()
    scripts = {BUILD: model}
    host = _host(hosts, tmp_path, scripts)
    asker = await _asker_at_work(host, scripts)
    child, _ = await host.ledger.create(
        lanlan_name="Lan", title="question", dispatch_text="question", source="ask", route="task_agent",
        parent_id=asker.id, name="ask-1",
    )
    session = host.task_agents._sessions[asker.id]
    told = _steered_into(host, asker.id)
    entered, proceed = asyncio.Event(), asyncio.Event()
    start = call_audit.start_call

    async def held_start(ledger, owner, kind, target):
        if target == "receive_answer" and not entered.is_set():
            entered.set()
            await proceed.wait()
        return await start(ledger, owner, kind, target)

    monkeypatch.setattr(call_audit, "start_call", held_start)
    sending = asyncio.create_task(host.task_agents._tell_parent(child, "completed", "answer fixture"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if change == "next_run":
            await host.task_agents._run_over(asker.id)
            assert host.permissions.current_run(asker.id)()
        if change == "closing":
            wait_model.set()
            await wait_until(lambda: session.idle, what="the parent waiting for its child")
            session.closing = True
        elif change == "ended":
            await host.ledger.transition(asker.id, "cancelled", reason="user stop")
        proceed.set()
        await asyncio.wait_for(sending, 5)
        if change == "closing":
            assert asker.id in host.task_agents._queue
            assert "answer fixture" in host.task_agents._resume[asker.id]
            await session.runtime.close(session.session_id)

            async def received():
                rows = await host.ledger.run(lambda db: call_audit.read_trace(db, asker.id, now=0))
                return sum(r["target"] == "receive_answer" and r["status"] == "completed" for r in rows) == 1

            await wait_until(received, what="the reopened session confirming the delayed answer")
            await wait_until(lambda: any("answer fixture" in _said(req)[-1] for req in model.requests),
                             what="the reopened session receiving the answer")
        elif change == "ended":
            assert not told and asker.id not in host.task_agents._queue
        else:
            assert len(told) == 1 and "answer fixture" in told[0]
    finally:
        proceed.set()
        wait_model.set()
        await sending


@pytest.mark.parametrize("second_refusal", [False, True])
async def test_explicit_runtime_refusal_settles_the_answer_and_retries_once(hosts, tmp_path, monkeypatch, second_refusal):
    release, model = _held()
    scripts = {BUILD: model}
    host = _host(hosts, tmp_path, scripts)
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    session = manager._sessions[asker.id]
    child, _ = await host.ledger.create(
        lanlan_name="Lan", title="question", dispatch_text="question", source="ask", route="task_agent",
        parent_id=asker.id, name="ask-1",
    )
    sent = []

    async def steer(session_id, text, *, serial, human):
        assert not human
        sent.append((serial, text))

    async def receipts():
        rows = await host.ledger.run(lambda db: call_audit.read_trace(db, asker.id, now=0))
        return [r["status"] for r in rows if r["target"] == "receive_answer"]

    monkeypatch.setattr(session.runtime, "steer", steer)
    try:
        await manager._tell_parent(child, "completed", "example answer")
        assert len(sent) == 1 and await receipts() == ["running"]
        error = {"type": "error", "session_id": asker.session_id, "command": "steer", "message": "busy"}
        await manager._handle({**error, "serial": sent[0][0] + 100})
        assert await receipts() == ["running"]
        await manager._handle({**error, "serial": sent[0][0]})
        await wait_until(lambda: len(sent) == 2, what="one redelivery of the refused answer")
        assert sent[0][1] == sent[1][1] and "example answer" in sent[1][1]
        if second_refusal:
            def unexpected_retry(*args):
                pytest.fail("a second refusal scheduled a third delivery")

            monkeypatch.setattr(manager, "_wake_closed_parent", unexpected_retry)
            await manager._handle({**error, "serial": sent[1][0]})
        else:
            await manager._handle({"type": "taken", "session_id": asker.session_id, "inputs": session.sent})
        await asyncio.gather(*manager._control_settlements)
        assert await receipts() == ["failed", "failed" if second_refusal else "completed"]
        assert len(sent) == 2
    finally:
        release.set()


@pytest.mark.parametrize("when", ["before_open", "during_open", "parent_run_ended"])
async def test_opening_an_ask_copy_rechecks_its_parent_loan(hosts, tmp_path, monkeypatch, when):
    release, held = _held()
    scripts = {BUILD: held, PHOTOS: _photos(), QUESTION: ScriptedLLM([[say("unused"), finish()]])}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    runtime = manager._runtimes.builtin()
    opened = []
    spec_for, start = manager._spec, runtime.start

    async def spec(*args, **kwargs):
        result = await spec_for(*args, **kwargs)
        if when == "before_open":
            await host.permission_store.set_mode("outside_read", "deny")
        return result

    async def opening(spec):
        opened.append(spec.session_id)
        await start(spec)
        if when == "during_open":
            await host.permission_store.set_mode("outside_read", "deny")
        elif when == "parent_run_ended":
            host.permissions.end_run(asker.id)

    monkeypatch.setattr(manager, "_spec", spec)
    monkeypatch.setattr(runtime, "start", opening)
    try:
        with pytest.raises(RuntimeError):
            await manager._callbacks().call(asker.session_id, "session_ask", {"session": "photos", "question": QUESTION})
        child, = await host.ledger.select(parent_id=asker.id)
        assert child.status in ("failed", "cancelled")
        assert opened == ([] if when == "before_open" else [child.session_id])
        assert not scripts[QUESTION].requests
        assert await host.ledger.run(lambda db: db.execute("SELECT status FROM messages WHERE kind='ask'").fetchone()[0]) == "void"

        async def cleared():
            copy = await host.ledger.get_session(child.session_id)
            return copy.status == "cleared" and not Path(copy.session_dir).exists()

        await wait_until(cleared, what="unused question copy removed")
    finally:
        release.set()


@pytest.mark.parametrize("when", ["before_open", "during_brief", "during_open"])
async def test_external_input_rotates_startup_authority_without_cancelling_the_task(hosts, tmp_path, monkeypatch, when):
    scripts = {BUILD: ScriptedLLM([[call("report", {"status": "ready", "summary": "finished"}), finish("tool_calls")]])}
    host = _host(hosts, tmp_path, scripts)
    marker = "private pre-rotation space rule"
    await host.space.write_rules(marker)
    manager = host.task_agents
    prepare = manager._spec
    runtime = manager._runtimes.builtin()
    start = runtime.start
    opened = []

    async def prepared(commission, *args, **kwargs):
        spec = await prepare(commission, *args, **kwargs)
        if when == "before_open":
            host.permissions.received_external_input(commission.id)
        return spec

    async def opening(spec):
        opened.append(spec)
        await start(spec)
        if when == "during_open":
            host.permissions.received_external_input(manager._held_by[spec.session_id])

    read_brief = host.space.brief
    reads = []

    async def reading(project, **kwargs):
        value = await read_brief(project, **kwargs)
        reads.append(value)
        if when == "during_brief" and len(reads) == 1:
            owner, = manager._sessions
            host.permissions.received_external_input(owner)
            await host.space.write_rules("updated after the peer note")
        return value

    monkeypatch.setattr(host.space, "brief", reading)
    monkeypatch.setattr(manager, "_spec", prepared)
    monkeypatch.setattr(runtime, "start", opening)
    receipt = await _dispatch(host, BUILD)
    result = await wait_status(host, receipt.commission_id, "done", "cancelled", "failed")
    assert result.status == "done"
    assert len(opened) == 1 and len(scripts[BUILD].requests) == 1
    rows = await host.ledger.run(lambda db: call_audit.read_trace(db, receipt.commission_id, now=0))
    if when == "during_brief":
        assert "updated after the peer note" in opened[0].instructions and marker not in opened[0].instructions
        assert [r["status"] for r in rows if r["target"] == "space_brief"] == ["denied", "completed"]
    else:
        assert marker in opened[0].instructions
        assert [r["status"] for r in rows if r["target"] == "space_brief"] == ["completed"]


async def test_with_the_clock_set_back_the_wait_is_until_enough_of_the_hour_is_old(ledger):
    # Written, the clock moved on, written again, and set back: more than the hour allows are
    # in it. Asked again once the first of them is an hour old, as many as allowed would still
    # be there: the wait is until enough of them are.
    from nekopower.host.ledger import MessageLimits

    asker, target = await _at_work(ledger, "asker"), await _at_work(ledger, "target")
    limits = MessageLimits(target_interval=0.0, per_hour=3, queue_max=100, dedup_seconds=0.0)

    async def note(body: str) -> Any:
        return await ledger.message_add(
            from_session=asker.session_id, from_commission=asker.id, to_session=target.session_id, body=body,
            depth=1, notify_when_done=False, notice_after=3600.0, limits=limits,
        )

    for index in range(3):
        assert (await note(f"early {index}"))[1] == ""
    ledger.clock.now = 5000.0
    for index in range(3):
        assert (await note(f"late {index}"))[1] == ""
    ledger.clock.now = 2000.0
    # Six in the hour around now. Once the three at 1000 are an hour old, the three at 5000
    # still are: the wait is until the first of those is.
    message, refusal, wait = await note("again")
    assert (message, refusal) == (None, "too_many")
    assert wait == 3600.0  # (5000 + 3600 - 2000, at most an hour)
    # Exactly as many as allowed: until the first of them is an hour old.
    ledger.clock.now = 5100.0
    assert await note("once more") == (None, "too_many", 3500.0)


async def test_no_copy_is_made_and_nothing_counted_where_no_place_is_free_for_it(hosts, tmp_path):
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts, max_task_agents=1)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    # The asker holds the one place there is.
    with pytest.raises(RuntimeError) as raised:
        await _ask(host, asker)
    assert str(raised.value) == words.ASK_REFUSALS["no_place"]
    assert await host.ledger.find_sessions(kind="fork") == []
    asked = await host.ledger.run(lambda conn: conn.execute("SELECT COUNT(*) FROM messages WHERE kind = 'ask'").fetchone()[0])
    assert asked == 0
    release.set()


async def test_a_copy_whose_place_was_taken_while_it_was_made_is_removed(hosts, tmp_path):
    # A place was free when the question was asked, and was taken while the copy was made: the
    # question is not handed over, and the copy made for it is removed at once.
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts, max_task_agents=2)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    fork = manager.fork_session

    async def and_the_place_is_taken(session_id: str, **kwargs: Any) -> Any:
        copy = await fork(session_id, **kwargs)
        manager._max_concurrent = 1
        return copy

    manager.fork_session = and_the_place_is_taken
    told = _steered_into(host, asker.id)
    with pytest.raises(RuntimeError) as raised:
        await _ask(host, asker)
    assert str(raised.value) == words.ASK_REFUSALS["no_place"]
    # Told so by the call alone: no answer of a copy comes besides.
    await asyncio.sleep(0.1)
    assert told == []
    # Nor does it count against what may be asked.
    asked = await host.ledger.run(
        lambda conn: [tuple(row) for row in conn.execute("SELECT kind, status FROM messages WHERE kind = 'ask'")]
    )
    assert asked == [("ask", "void")]
    [child] = await host.ledger.select(parent_id=asker.id)
    assert child.status == "failed"
    copy = await host.ledger.get_session(child.session_id)
    assert copy.status == "cleared" and not Path(copy.session_dir).exists()
    # The session it was copied from is as it was.
    assert (await host.ledger.get_session(photos.session_id)).status != "cleared"
    assert scripts[QUESTION].requests == []
    release.set()


async def test_a_copy_whose_files_cannot_be_removed_is_not_put_on_record_as_cleared(hosts, tmp_path, monkeypatch):
    # Put on record as cleared, a copy whose files are still there would be passed over by the
    # removal of old sessions for good. It stays as it is, for that removal.
    import shutil

    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts, max_task_agents=2)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    fork = manager.fork_session

    async def and_the_place_is_taken(session_id: str, **kwargs: Any) -> Any:
        copy = await fork(session_id, **kwargs)
        manager._max_concurrent = 1
        return copy

    manager.fork_session = and_the_place_is_taken
    monkeypatch.setattr(shutil, "rmtree", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError):
        await _ask(host, asker)
    [child] = await host.ledger.select(parent_id=asker.id)
    copy = await host.ledger.get_session(child.session_id)
    assert copy.status != "cleared" and Path(copy.session_dir).exists()
    release.set()


async def test_a_copy_that_cannot_be_started_is_said_so_and_removed(hosts, tmp_path):
    # Not for want of a place: the call says why, in the words the asker is told by the answer
    # ``submit`` hands back, and the copy goes.
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    give = manager._give_session

    async def cannot_be_given(commission: Any) -> Any:
        if commission.source == "ask":
            raise OSError("the runtime is gone")
        return await give(commission)

    manager._give_session = cannot_be_given
    told = _steered_into(host, asker.id)
    with pytest.raises(RuntimeError) as raised:
        await _ask(host, asker)
    said = str(raised.value)
    assert said.startswith('Not asked: the copy of "photos" could not be started') and "the runtime is gone" in said
    await wait_until(lambda: told, what="the asker being told")
    [text] = told
    assert text.startswith('[answer from "photos": failed]') and "the runtime is gone" in text
    asked = await host.ledger.run(
        lambda conn: [tuple(row) for row in conn.execute("SELECT kind, status FROM messages WHERE kind = 'ask'")]
    )
    assert asked == [("ask", "void")]
    [child] = await host.ledger.select(parent_id=asker.id)
    copy = await host.ledger.get_session(child.session_id)
    assert copy.status == "cleared" and not Path(copy.session_dir).exists()
    release.set()


async def test_two_questions_asked_at_once_are_not_named_alike(hosts, tmp_path):
    release, held = _held()
    answers = [[say("An answer."), finish()], [say("Another answer."), finish()]]
    scripts = {QUESTION: ScriptedLLM(answers), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts, max_task_agents=4)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    fork, team, made, both = manager.fork_session, manager._team, [], asyncio.Event()

    async def made_together(session_id: str, **kwargs: Any) -> Any:
        # Both copies are made before either question goes on, so that both are named at once.
        copy = await fork(session_id, **kwargs)
        made.append(copy)
        if len(made) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 10)
        return copy

    async def read_a_while_ago(commission_id: str) -> Any:
        # What was read is a while old by the time a name is chosen from it.
        found = await team(commission_id)
        await asyncio.sleep(0.2)
        return found

    manager.fork_session = made_together
    manager._team = read_a_while_ago
    await asyncio.gather(_ask(host, asker), _ask(host, asker))
    children = await host.ledger.select(parent_id=asker.id)
    assert sorted(child.name for child in children) == ["ask-1", "ask-2"]
    release.set()


async def test_a_question_and_a_task_agent_started_at_once_are_not_named_alike(hosts, tmp_path):
    # A task agent its lead starts may be given any name, that of a question too: it is named
    # under the same hold as a question, and the two are not filed under one name.
    release, held = _held()
    part = "Make the little part."
    scripts = {
        part: ScriptedLLM([[say("Done."), finish()]]),
        QUESTION: ScriptedLLM([[say("An answer."), finish()]]),
        PHOTOS: _photos(),
        BUILD: held,
    }
    host = _host(hosts, tmp_path, scripts, max_task_agents=4)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    fork, team = manager.fork_session, manager._team
    forked, reading, go_on = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def copied_then_held(session_id: str, **kwargs: Any) -> Any:
        copy = await fork(session_id, **kwargs)
        forked.set()
        await asyncio.wait_for(go_on.wait(), 10)
        return copy

    async def read_a_while_ago(commission_id: str) -> Any:
        # What was read is a while old by the time a name is chosen from it.
        found = await team(commission_id)
        reading.set()
        await asyncio.sleep(0.2)
        return found

    manager.fork_session = copied_then_held
    manager._team = read_a_while_ago
    asking = asyncio.ensure_future(_ask(host, asker))
    await asyncio.wait_for(forked.wait(), 10)
    # The task agent's names are read first, and the question's while that reading is not filed yet.
    starting = asyncio.ensure_future(
        manager._cb_subagent_start(asker.session_id, {"name": "ask-1", "prompt": part, "description": "a part"})
    )
    await asyncio.wait_for(reading.wait(), 10)
    go_on.set()
    await asyncio.gather(asking, starting)
    names = [child.name for child in await host.ledger.select(parent_id=asker.id)]
    assert len(names) == 2 and len(set(names)) == 2
    release.set()


async def test_what_a_task_agent_hands_back_is_not_steered_into_an_asker_that_was_stopped(hosts, tmp_path):
    # The asker was stopped, and its session is not closed yet: what one of its task agents
    # hands back (a question that failed, say) starts no turn there.
    release, held = _held()
    scripts = {PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    await _at_rest(host, scripts)
    asker = await _asker_at_work(host, scripts)
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        parent_id=asker.id, name="part",
    )
    told = _steered_into(host, asker.id)
    # At work, it is told.
    await host.task_agents._tell_parent(child, "failed", "it went wrong")
    assert len(told) == 1
    # Stopped, with its session still open: not told.
    await host.ledger.transition(asker.id, "cancelled", reason="stopped by the user")
    assert asker.id in host.task_agents._sessions
    await host.task_agents._tell_parent(child, "failed", "it went wrong again")
    assert len(told) == 1
    release.set()


@pytest.mark.parametrize("ended", ["done", "failed", "blocked"])
async def test_what_a_task_agent_hands_back_is_not_steered_into_an_asker_whose_run_is_over(hosts, tmp_path, ended):
    # Its run ended, and its session is not closed yet: the task agents it started are being
    # stopped, and what one of them hands back starts no turn there either.
    release, held = _held()
    scripts = {PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    await _at_rest(host, scripts)
    asker = await _asker_at_work(host, scripts)
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        parent_id=asker.id, name="part",
    )
    told = _steered_into(host, asker.id)
    await host.ledger.transition(asker.id, ended, reason="its run ended")
    assert asker.id in host.task_agents._sessions
    await host.task_agents._tell_parent(child, "completed", "it is done")
    assert told == []
    release.set()


async def test_a_question_whose_asker_is_cancelled_while_the_copy_is_made_is_answered_all_the_same(hosts, tmp_path):
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    manager = host.task_agents
    fork, entered, go_on = manager.fork_session, asyncio.Event(), asyncio.Event()

    async def slow(session_id: str, **kwargs: Any) -> Any:
        entered.set()
        await go_on.wait()
        return await fork(session_id, **kwargs)

    manager.fork_session = slow
    told = _steered_into(host, asker.id)
    asking = asyncio.ensure_future(_ask(host, asker))
    await asyncio.wait_for(entered.wait(), 5)
    asking.cancel()
    await asyncio.gather(asking, return_exceptions=True)
    go_on.set()
    await wait_until(lambda: _children_of(host, asker.id), what="the question being filed")
    [child] = await host.ledger.select(parent_id=asker.id)
    child = await wait_status(host, child.id, "done", "failed", "cancelled", "blocked")
    assert child.status == "done"
    await wait_until(lambda: any("An answer." in text for text in told), what="the answer reaching the asker")
    release.set()


async def test_a_question_whose_asker_is_cancelled_while_it_is_counted_is_asked_all_the_same(hosts, tmp_path):
    # The ledger writes in a thread of its own, which a cancelled caller does not stop: a
    # question counted for an asker that gave up the call is still asked (or not counted),
    # and is not left counting against what may be asked with nothing asked.
    release, held = _held()
    scripts = {QUESTION: ScriptedLLM([[say("An answer."), finish()]]), PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    photos = await _at_rest(host, scripts)
    await host.ledger.update_session(photos.session_id, name="photos")
    asker = await _asker_at_work(host, scripts)
    ask_add, entered, go_on = host.ledger.ask_add, asyncio.Event(), asyncio.Event()

    async def written_behind_the_caller(**kwargs: Any) -> Any:
        writing = asyncio.ensure_future(ask_add(**kwargs))
        entered.set()
        await go_on.wait()
        return await writing

    host.ledger.ask_add = written_behind_the_caller  # type: ignore[method-assign]
    told = _steered_into(host, asker.id)
    asking = asyncio.ensure_future(_ask(host, asker))
    await asyncio.wait_for(entered.wait(), 5)
    asking.cancel()
    await asyncio.gather(asking, return_exceptions=True)
    go_on.set()
    await wait_until(lambda: _children_of(host, asker.id), what="the question being filed")
    [child] = await host.ledger.select(parent_id=asker.id)
    child = await wait_status(host, child.id, "done", "failed", "cancelled", "blocked")
    assert child.status == "done"
    await wait_until(lambda: any("An answer." in text for text in told), what="the answer reaching the asker")
    asked = await host.ledger.run(
        lambda conn: [tuple(row) for row in conn.execute("SELECT kind, status FROM messages WHERE kind = 'ask'")]
    )
    assert asked == [("ask", "delivered")]
    release.set()


async def test_whether_the_asker_was_stopped_is_asked_again_where_the_ledger_cannot_be_read_at_first(hosts, tmp_path):
    release, held = _held()
    scripts = {PHOTOS: _photos(), BUILD: held}
    host = _host(hosts, tmp_path, scripts)
    await _at_rest(host, scripts)
    asker = await _asker_at_work(host, scripts)
    child, _created = await host.ledger.create(
        lanlan_name="Lan", title="part", dispatch_text="part", source="task_agent", route="task_agent",
        parent_id=asker.id, name="part",
    )
    told = _steered_into(host, asker.id)
    await host.ledger.transition(asker.id, "cancelled", reason="stopped by the user")
    get, failed = host.ledger.get, []

    async def unreadable_once(commission_id: str) -> Any:
        if commission_id == asker.id and not failed:
            failed.append(commission_id)
            raise OSError("the ledger is locked")
        return await get(commission_id)

    host.ledger.get = unreadable_once  # type: ignore[method-assign]
    await host.task_agents._tell_parent(child, "failed", "it went wrong")
    host.ledger.get = get  # type: ignore[method-assign]
    # Read again, it is known to be stopped: not told.
    assert failed == [asker.id] and told == []
    release.set()
