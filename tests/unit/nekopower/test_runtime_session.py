"""A task agent session end to end with a scripted model: commands, events, transcript."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from nekopower.runtime import session as session_module
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.loop.session import CustomEntry, SessionState
from nekopower.runtime.loop.session.jsonl import entry_to_json_line
from nekopower.runtime.session import (
    TRANSCRIPT_FILE,
    SessionError,
    SessionRecorder,
    TranscriptStorage,
)
from tests.unit.nekopower.fakes import (
    ScriptedLLM,
    allow_all,
    call,
    finish,
    make_spec,
    open_session,
    say,
    think,
    usage,
)


def _roles(request: list[dict]) -> list[str]:
    return [message["role"] for message in request]


async def test_prompt_runs_a_tool_and_reports_every_step(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    (Path(spec.workdir) / "notes.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    llm = ScriptedLLM(
        [
            [say("Reading "), say("it."), call("read", {"file_path": "notes.txt"}), finish("tool_calls"), usage(100, 7)],
            [say("Done."), finish(), usage(140, 3)],
        ]
    )
    session, events = await open_session(spec, llm)
    try:
        started = events.of("started")[0]
        assert started["resumed"] is False
        assert {"read", "write", "edit", "glob", "grep", "web_fetch", "todo_write"} <= set(started["tools"])
        # Host-backed tools and read_image are withheld without a host or image support.
        assert not {"report", "ask_user_question", "web_search", "subagent", "read_image"} & set(started["tools"])

        session.prompt("What is in notes.txt?")
        ended = await events.wait_ended()

        assert ended["reason"] == "completed"
        assert ended["text"] == "Done."
        assert "".join(event["delta"] for event in events.of("text")) == "Reading it.Done."
        tool_start = events.of("tool_start")[0]
        assert tool_start["tool_name"] == "read"
        assert tool_start["args"] == {"file_path": "notes.txt"}
        tool_end = events.of("tool_end")[0]
        assert tool_end["is_error"] is False
        assert "1: alpha\n2: beta" in tool_end["text"]
        assert [event["context_tokens"] for event in events.of("usage")] == [107, 143]
        assert [event["seq"] for event in events.events] == list(range(1, len(events.events) + 1))

        # The second request carries the tool call and its result back to the model.
        second = llm.requests[1]
        assert second[0]["role"] == "system"
        assert _roles(second)[-2:] == ["assistant", "tool"]
        assert second[-2]["tool_calls"][0]["function"]["name"] == "read"
        assert "1: alpha" in second[-1]["content"]
        # Changing facts ride in a message, not in the system prompt.
        assert second[1]["role"] == "user" and second[1]["content"].startswith("<runtime_context>")
        assert second[2] == {"role": "user", "content": "What is in notes.txt?"}
        assert llm.requests[0][0]["content"] == second[0]["content"]
    finally:
        await session.close()

    lines = (Path(spec.session_dir) / TRANSCRIPT_FILE).read_text(encoding="utf-8").splitlines()
    types = [json.loads(line)["type"] for line in lines]
    assert types[0] == "session_info"
    assert types.count("message") == 4  # prompt, assistant, tool result, assistant
    assert events.events[-1]["type"] == "ended" and events.events[-1]["reason"] == "closed"


async def test_prompt_is_rejected_while_running_and_abort_stops_the_stream(tmp_path: Path) -> None:
    release = asyncio.Event()

    async def hang() -> None:
        await release.wait()

    llm = ScriptedLLM([[say("thinking"), hang], [say("second run"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("go")
        await events.wait_for(lambda event: event["type"] == "text")
        with pytest.raises(SessionError):
            session.prompt("again")

        assert session.abort() is True
        ended = await events.wait_ended()
        assert ended["reason"] == "aborted"
        assert ended["stop_reason"] == "aborted"
        # The model stream was closed rather than left to finish.
        assert llm.closed_streams == 1
        assert not session.running
        assert session.abort() is False

        mark = len(events.events)
        session.prompt("go again")
        ended = await events.wait_ended(start=mark)
        assert ended["reason"] == "completed"
        assert ended["text"] == "second run"
        # The aborted partial answer stays in history; the new prompt follows it.
        assert _roles(llm.requests[1])[-1] == "user"
    finally:
        release.set()
        await session.close()


async def test_steer_reaches_the_model_before_its_next_request(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    holder: dict[str, object] = {}

    async def steer_now() -> None:
        holder["session"].steer("Also check the tests.")  # type: ignore[union-attr]

    llm = ScriptedLLM(
        [
            [steer_now, call("todo_write", {"todos": [{"content": "look", "status": "in_progress"}]}), finish("tool_calls")],
            [say("ok"), finish()],
        ]
    )
    session, events = await open_session(spec, llm)
    holder["session"] = session
    try:
        session.prompt("Start.")
        await events.wait_ended()
        second = llm.requests[1]
        # Order: ... assistant tool call, its result, then the steered text.
        assert _roles(second)[-3:] == ["assistant", "tool", "user"]
        assert second[-1]["content"].startswith("Also check the tests.")
        assert "<system-reminder>" in second[-1]["content"]
        assert len(llm.requests) == 2
        # Each text it was given is told of once, by its number, when it is in the
        # conversation and on the disk: the steered one after what the request under way put out.
        kinds = [(event["type"], event.get("inputs")) for event in events.events if event["type"] in ("taken", "tool_start")]
        assert [kind for kind in kinds if kind[0] == "taken"] == [("taken", 1), ("taken", 2)]
        assert kinds.index(("tool_start", None)) < kinds.index(("taken", 2))
        # Both before the run is said to be over.
        order = [event["type"] for event in events.events]
        assert order.index("ended") > max(index for index, kind in enumerate(order) if kind == "taken")
    finally:
        await session.close()


async def test_a_text_that_is_dropped_before_it_is_in_the_conversation_is_never_told_of_as_taken(
    tmp_path: Path,
) -> None:
    holder: dict[str, object] = {}
    steered, gate = asyncio.Event(), asyncio.Event()

    async def steer_and_wait() -> None:
        holder["session"].steer("Also check the tests.")  # type: ignore[union-attr]
        steered.set()
        await gate.wait()

    llm = ScriptedLLM([[steer_and_wait, say("ok"), finish()], [say("again"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    holder["session"] = session
    try:
        session.prompt("Start.")
        try:
            await asyncio.wait_for(steered.wait(), 10.0)
        except asyncio.TimeoutError:
            pytest.fail(f"the text was never steered in; the session said: {events.events}")
        # Stopped while the steered text waits for the next request: it is dropped.
        assert session.abort() is True
        ended = await events.wait_ended()
        assert ended["reason"] == "aborted" and ended["inputs"] == 2
        assert [event["inputs"] for event in events.of("taken")] == [1]
        # What is given next is told of by its own number.
        mark = len(events.events)
        session.prompt("Go on.")
        await events.wait_ended(start=mark)
        assert [event["inputs"] for event in events.of("taken")] == [1, 3]
        # And what was dropped is not kept to be looked for.
        assert session._given == [] and session._not_human == []
    finally:
        gate.set()
        await session.close()


async def test_a_text_is_told_of_as_taken_once_it_is_on_the_disk_and_not_before(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    writing, asked = asyncio.Event(), asyncio.Event()

    async def reached() -> None:
        asked.set()

    llm = ScriptedLLM([[reached, say("ok"), finish()], [say("again"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    append = session._recorder._append_blocking
    written = __import__("threading").Event()
    held: list[str] = []

    def waiting(entry: object) -> None:
        # The disk is slow: nothing is written until it lets go.
        held.append(type(entry).__name__)
        loop.call_soon_threadsafe(writing.set)
        written.wait(10.0)
        append(entry)

    session._recorder._append_blocking = waiting  # type: ignore[method-assign]
    try:
        session.prompt("Start.")
        # Until the write is being made, and the model was asked with the text in front of it.
        await asyncio.wait_for(writing.wait(), 5.0)
        await asyncio.wait_for(asked.wait(), 5.0)
        # In the conversation, and not on the disk: not told of.
        assert held and events.of("taken") == []
        written.set()
        await events.wait_ended()
        assert [event["inputs"] for event in events.of("taken")] == [1]
    finally:
        written.set()
        await session.close()


async def test_a_text_whose_record_could_not_be_written_is_not_told_of_as_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "APPEND_RETRY_DELAYS", ())
    llm = ScriptedLLM([[say("ok"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)

    def failing(entry: object) -> None:
        raise OSError("the disk is full")

    session._recorder._append_blocking = failing  # type: ignore[method-assign]
    session._recorder._is_saved_blocking = lambda entry: False  # type: ignore[method-assign]
    try:
        session.prompt("Start.")
        ended = await events.wait_ended()
        # The run went on (a failed write does not stop it); whoever sent the text is not told it is kept.
        assert ended["reason"] == "completed" and events.of("taken") == []
    finally:
        await session.close()


async def test_a_text_no_person_wrote_does_not_make_the_run_one_the_user_spoke_in(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    seen: list[bool] = []

    async def look() -> None:
        seen.append(holder["session"].in_direct_human_turn())

    llm = ScriptedLLM([[look, say("ok"), finish()], [look, say("ok"), finish()], [look, say("ok"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    holder["session"] = session
    try:
        # A note from another session, or a time that has come: text in the conversation, and nobody's word.
        mark = len(events.events)
        session.steer("A note from another task agent session.", human=False)
        await events.wait_ended(start=mark)
        mark = len(events.events)
        session.prompt("A wake you set is due.", human=False)
        await events.wait_ended(start=mark)
        # What the user says is.
        mark = len(events.events)
        session.prompt("Go on.")
        await events.wait_ended(start=mark)
        assert seen == [False, False, True]
    finally:
        await session.close()


async def test_follow_up_waits_until_the_run_has_nothing_left(tmp_path: Path) -> None:
    holder: dict[str, object] = {}

    async def queue_follow_up() -> None:
        holder["session"].follow_up("Then summarize.")  # type: ignore[union-attr]

    llm = ScriptedLLM(
        [
            [queue_follow_up, call("todo_write", {"todos": [{"content": "a", "status": "completed"}]}), finish("tool_calls")],
            [say("first part done"), finish()],
            [say("summary"), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm)
    holder["session"] = session
    try:
        session.prompt("Do the first part.")
        ended = await events.wait_ended()
        assert ended["text"] == "summary"
        assert len(events.of("ended")) == 1
        # The follow-up was not in the request that followed the tool call ...
        assert all(message.get("content") != "Then summarize." for message in llm.requests[1])
        # ... it arrived only after the model had finished that work.
        third = llm.requests[2]
        assert third[-1] == {"role": "user", "content": "Then summarize."}
        assert third[-2]["content"] == "first part done"
    finally:
        await session.close()


async def test_what_waited_behind_a_run_that_went_wrong_does_not_come_up_behind_what_is_said_next(tmp_path: Path) -> None:
    session: Any = None

    async def said_meanwhile() -> None:
        session.steer("make it blue")
        session.follow_up("the drafts are listed", human=False)

    llm = ScriptedLLM([[said_meanwhile, RuntimeError("the model went away")], [say("Done."), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("Draw the chart.")
        ended = await events.wait_ended()
        # Whoever gave it is told how much the session had been given, and that only the first was taken.
        assert (ended["reason"], ended["given"]) == ("error", 3)
        assert [event["inputs"] for event in events.of("taken")] == [1]

        events.events.clear()
        session.prompt("Go on.")
        ended = await events.wait_ended()
        said = [message["content"] for message in llm.last_request() if message["role"] == "user"]
        assert (ended["given"], said[-1]) == (4, "Go on.")
        assert not [text for text in said if "make it blue" in str(text) or "the drafts are listed" in str(text)]
        assert [event["inputs"] for event in events.of("taken")] == [4]
    finally:
        await session.close()


async def test_what_is_given_after_a_redirect_is_counted_after_it(tmp_path: Path) -> None:
    session: Any = None

    async def told_otherwise() -> None:
        session.redirect("Write the summary instead.")
        # The run that is stopped by it has not ended yet.
        session.steer("the drafts are listed", human=False)
        await asyncio.sleep(0)

    llm = ScriptedLLM([[told_otherwise, say("…"), finish()], [say("Done."), finish()], [say("Noted."), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("Draw the chart.")
        stopped = await events.wait_ended()
        # Of the texts the session was given, the one that stopped it and the one after it are not that run's.
        assert (stopped["redirected"], stopped["inputs"], stopped["given"]) == (True, 1, 3)
        events.events.clear()
        await events.wait_ended()
        said = [str(message["content"]) for message in llm.last_request() if message["role"] == "user"]
        assert said.index("Write the summary instead.") < next(at for at, text in enumerate(said) if "drafts are listed" in text)
        assert [event["inputs"] for event in events.of("taken")] == [2, 3]
    finally:
        await session.close()


async def test_what_waits_as_a_run_fails_is_read_with_what_it_is_redirected_to_just_then(tmp_path: Path) -> None:
    session: Any = None

    async def handed_back() -> None:
        session.steer("the drafts are listed", human=False)

    llm = ScriptedLLM([[handed_back, RuntimeError("the model went away")], [say("Noted."), finish()], [say("Done."), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    flush, once = session._recorder.flush, []

    async def redirected_meanwhile() -> None:
        await flush()
        if not once:
            once.append(1)
            session.redirect("Write the summary instead.")

    session._recorder.flush = redirected_meanwhile
    try:
        session.prompt("Draw the chart.")
        stopped = await events.wait_ended()
        assert stopped["redirected"] is True
        events.events.clear()
        await events.wait_ended()
        said = [str(message["content"]) for message in llm.last_request() if message["role"] == "user"]
        assert any("Write the summary instead." in text for text in said) and any("the drafts are listed" in text for text in said)
    finally:
        await session.close()


async def test_what_is_given_as_a_run_is_about_to_end_is_read_before_it_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nekopower.runtime import session as runtime_session

    looks, said = runtime_session.next_goal_round, []

    def as_it_looks_for_more(goals: Any) -> Any:
        if not said:
            said.append("Use blue.")
            session.steer(said[0])
        return looks(goals)

    monkeypatch.setattr(runtime_session, "next_goal_round", as_it_looks_for_more)
    llm = ScriptedLLM([[say("Done."), finish()], [say("Blue."), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("Draw the chart.")
        ended = await events.wait_ended()
        # Told as over with that unread, the commission would be done and nobody would say it again.
        assert [event["inputs"] for event in events.of("taken")] == [1, 2] and len(events.of("ended")) == 1
        assert (ended["reason"], ended["text"], ended["given"]) == ("completed", "Blue.", 2)
    finally:
        await session.close()


async def test_what_waits_to_be_read_is_given_back_by_the_number_it_was_sent_under(tmp_path: Path) -> None:
    session: Any = None

    async def more_is_said() -> None:
        # (The same words twice: which of them is meant is told by the number.)
        for serial, text in ((11, "Use blue."), (12, "Use blue."), (13, "Add a legend.")):
            session.steer(text, serial=serial)
        assert session.withdraw(12) and not session.withdraw(12) and not session.withdraw(99)

    llm = ScriptedLLM([[more_is_said, call("todo_write", {"todos": [{"content": "look", "status": "in_progress"}]}), finish("tool_calls")],
                       [say("ok"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("Draw the chart.")
        ended = await events.wait_ended()
        assert [(event["serial"], event["done"]) for event in events.of("withdrawn")] == [(12, True), (12, False), (99, False)]
        said = [message["content"] for message in llm.requests[-1] if message["role"] == "user"]
        assert sum("Use blue." in text for text in said) == 1 and sum("Add a legend." in text for text in said) == 1
        # Its number stays unused.
        assert [event["inputs"] for event in events.of("taken")] == [1, 2, 4] and ended["inputs"] == ended["given"] == 4
        # What it has read it does not give back.
        assert not session.withdraw(13)
    finally:
        await session.close()


async def test_what_a_run_goes_on_for_as_it_was_about_to_end_is_not_given_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Given back then, the model would be asked once more with nothing new to answer."""
    from nekopower.runtime import session as runtime_session

    looks, said = runtime_session.next_goal_round, []

    def as_it_looks_for_more(goals: Any) -> Any:
        if not said:
            said.append(True)
            session.steer("Use blue.", serial=7)
            goes_on = session.harness.continue_

            def begun() -> Any:
                stream = goes_on()
                said.append(session.withdraw(7))
                return stream

            monkeypatch.setattr(session.harness, "continue_", begun)
        return looks(goals)

    monkeypatch.setattr(runtime_session, "next_goal_round", as_it_looks_for_more)
    llm = ScriptedLLM([[say("Done."), finish()], [say("Blue."), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("Draw the chart.")
        await events.wait_ended()
        assert said == [True, False] and len(llm.requests) == 2 and "Use blue." in str(llm.requests[-1][-1]["content"])
        # What is said once that was read is to be had back as before.
        assert session.harness._begun_for_queued is False
    finally:
        await session.close()


async def test_a_report_says_which_of_what_it_was_given_it_knew_of(tmp_path: Path) -> None:
    session: Any = None

    async def more_is_said() -> None:
        session.steer("Use blue.")

    async def report(_session_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        return {}

    def reports(what: str, call_id: str) -> list[Any]:
        return [call("report", {"status": "ready", "summary": what}, call_id), finish("tool_calls")]

    llm = ScriptedLLM([[more_is_said, *reports("drawn", "c1")], reports("blue", "c2")])
    session, events = await open_session(make_spec(tmp_path), llm, HostCallbacks(report=report))
    try:
        session.prompt("Draw the chart.")
        await events.wait_ended()
        assert [(event["summary"], event["given"]) for event in events.of("report")] == [("drawn", 1), ("blue", 2)]
    finally:
        await session.close()


async def test_steer_and_follow_up_start_a_run_on_an_idle_session(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("one"), finish()], [say("two"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.steer("first")
        await events.wait_ended()
        mark = len(events.events)
        session.follow_up("second")
        ended = await events.wait_ended(start=mark)
        assert ended["text"] == "two"
        assert llm.requests[1][-1]["content"] == "second"
    finally:
        await session.close()


async def test_reasoning_and_tool_signature_return_to_the_model_unchanged(tmp_path: Path) -> None:
    signature = {"google": {"thought_signature": "c2lnbmF0dXJl"}}
    llm = ScriptedLLM(
        [
            [
                think("The user wants the list. "),
                think("Use glob."),
                call("glob", {"pattern": "*.md"}, extra_content=signature),
                finish("tool_calls"),
            ],
            [think("No files."), say("None found."), finish()],
            [say("ok"), finish()],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("List markdown files.")
        await events.wait_ended()
        assistant = llm.requests[1][-2]
        assert assistant["reasoning_content"] == "The user wants the list. Use glob."
        assert assistant["tool_calls"][0]["extra_content"] == signature
        # Reasoning text is not part of the visible text stream.
        assert "".join(event["delta"] for event in events.of("text")) == "None found."

        mark = len(events.events)
        session.prompt("Thanks.")
        await events.wait_ended(start=mark)
        # A turn without tool calls sends no reasoning back.
        final_turn = [m for m in llm.requests[2] if m["role"] == "assistant"][-1]
        assert final_turn == {"role": "assistant", "content": "None found."}
    finally:
        await session.close()


async def test_a_session_continues_from_its_transcript(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    first = ScriptedLLM([[say("Noted: the code word is heron."), finish()]])
    session, events = await open_session(spec, first)
    session.prompt("Remember the code word heron.")
    await events.wait_ended()
    await session.close()

    second = ScriptedLLM([[say("heron"), finish()]])
    session, events = await open_session(spec, second)
    try:
        assert events.of("started")[0]["resumed"] is True
        session.prompt("What was the code word?")
        await events.wait_ended()
        contents = [message["content"] for message in second.requests[0]]
        assert "Remember the code word heron." in contents
        assert "Noted: the code word is heron." in contents
        assert contents[-1] == "What was the code word?"
    finally:
        await session.close()


async def test_a_transcript_cut_off_mid_entry_can_still_be_resumed(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    first = ScriptedLLM([[say("Noted: the code word is heron."), finish()]])
    session, events = await open_session(spec, first)
    session.prompt("Remember the code word heron.")
    await events.wait_ended()
    await session.close()

    transcript = Path(spec.session_dir) / TRANSCRIPT_FILE
    intact = transcript.read_bytes()
    assert intact.endswith(b"\n")
    # The process died while it was appending the next entry.
    transcript.write_bytes(intact + b'{"type":"message","id":"torn","message":{"role":"us')

    second = ScriptedLLM([[say("heron"), finish()]])
    session, events = await open_session(spec, second)
    try:
        assert events.of("started")[0]["resumed"] is True
        session.prompt("What was the code word?")
        await events.wait_ended()
        contents = [message["content"] for message in second.requests[0]]
        assert "Remember the code word heron." in contents
        assert "Noted: the code word is heron." in contents
    finally:
        await session.close()
    # The fragment is gone, nothing saved before it was touched, and what was
    # appended afterwards is whole lines again.
    after = transcript.read_bytes()
    assert after.startswith(intact) and len(after) > len(intact)
    lines = after.split(b"\n")
    assert lines[-1] == b""
    assert all(isinstance(json.loads(line), dict) for line in lines[:-1])


def test_only_an_incomplete_last_line_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "transcript.jsonl"
    storage = TranscriptStorage(path)
    assert storage.drop_torn_tail() is False  # no file yet

    path.write_bytes(b"")
    assert storage.drop_torn_tail() is False
    path.write_bytes(b'{"a": 1}\n{"b": 2}\n')
    assert storage.drop_torn_tail() is False

    # A whole entry that only lacks its newline is kept.
    path.write_bytes(b'{"a": 1}\n{"b": 2}')
    assert storage.drop_torn_tail() is True
    assert path.read_bytes() == b'{"a": 1}\n{"b": 2}\n'

    # A fragment is removed, also when it is cut inside a character.
    path.write_bytes(b'{"a": 1}\n{"b": "' + "猫".encode("utf-8")[:2])
    assert storage.drop_torn_tail() is True
    assert path.read_bytes() == b'{"a": 1}\n'
    path.write_bytes(b'{"only": ')
    assert storage.drop_torn_tail() is True
    assert path.read_bytes() == b""


async def test_a_failed_transcript_write_is_retried_and_leaves_no_dangling_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "APPEND_RETRY_DELAYS", (0.01, 0.01))
    path = tmp_path / "transcript.jsonl"
    recorder = SessionRecorder(path)
    assert await recorder.read_all() == []
    append = recorder._storage.append
    # What goes wrong at each attempt to write an entry, in order.
    plan = {
        "b-cut-short": ["half written"],
        "c-not-synced": ["written, then failed"],
        "e-never": ["nothing written"] * 9,
    }
    attempts: list[str] = []

    async def flaky(entry: CustomEntry) -> None:
        label = entry.data["label"]
        attempts.append(label)
        trouble = plan[label].pop(0) if plan.get(label) else None
        if trouble == "nothing written":
            raise OSError("disk full")
        if trouble == "half written":
            line = entry_to_json_line(entry).encode("utf-8")
            with path.open("ab") as file:
                file.write(line[: len(line) // 2])
            raise OSError("disk full")
        await append(entry)
        if trouble == "written, then failed":
            raise OSError("could not sync")

    monkeypatch.setattr(recorder._storage, "append", flaky)
    for label in ("a", "b-cut-short", "c-not-synced", "d", "e-never", "f", "g"):
        recorder.link(CustomEntry(namespace="test", data={"label": label}))
    await recorder.close()

    saved = await SessionRecorder(path).read_all()
    labels = [entry.data["label"] for entry in saved]
    # The half-written entry was cleaned up and written again in its place. The
    # one that reached the file before its write failed is there once, not twice.
    assert labels == ["a", "b-cut-short", "c-not-synced", "d", "f", "g"]
    assert attempts[:5] == ["a", "b-cut-short", "b-cut-short", "c-not-synced", "d"]
    # The entry that never could be written was given up after three attempts.
    assert attempts.count("e-never") == 3
    by_label = {entry.data["label"]: entry for entry in saved}
    # Its successor hangs off the last entry that did reach the disk.
    assert by_label["f"].parent_id == by_label["d"].id
    assert by_label["g"].parent_id == by_label["f"].id
    # So no parent is missing, no id is there twice, and the transcript loads.
    SessionState.from_entries(saved)


async def test_failing_to_look_at_the_file_does_not_lead_to_a_second_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "APPEND_RETRY_DELAYS", (0.01, 0.01))
    path = tmp_path / "transcript.jsonl"
    recorder = SessionRecorder(path)
    assert await recorder.read_all() == []
    append = recorder._storage.append
    last_entry_id = recorder._storage.last_entry_id
    troubles = {"sync": 1, "look": 1}

    async def synced_late(entry: CustomEntry) -> None:
        await append(entry)
        if troubles["sync"]:
            troubles["sync"] -= 1
            raise OSError("could not sync")

    def unreadable_once() -> str | None:
        if troubles["look"]:
            troubles["look"] -= 1
            raise OSError("temporary read error")
        return last_entry_id()

    monkeypatch.setattr(recorder._storage, "append", synced_late)
    monkeypatch.setattr(recorder._storage, "last_entry_id", unreadable_once)
    recorder.link(CustomEntry(namespace="test", data={"label": "only"}))
    recorder.link(CustomEntry(namespace="test", data={"label": "next"}))
    await recorder.close()

    saved = await SessionRecorder(path).read_all()
    # The first attempt put the entry in the file and then failed. The second
    # could not look at the file. The third looked, found the entry there and
    # did not write it again.
    assert troubles == {"sync": 0, "look": 0}
    assert [entry.data["label"] for entry in saved] == ["only", "next"]
    SessionState.from_entries(saved)


async def test_an_abort_right_after_prompt_stops_the_run_before_it_starts(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("second answer"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    try:
        session.prompt("do something")
        # Same step of the event loop: the run's task has not run yet.
        assert session.abort() is True
        ended = await events.wait_ended()
        assert ended["reason"] == "aborted"
        assert llm.requests == []

        # The session is usable afterwards.
        mark = len(events.events)
        session.prompt("again")
        again = await events.wait_ended(start=mark)
        assert (again["reason"], again["text"]) == ("completed", "second answer")
    finally:
        await session.close()


async def test_a_relative_session_dir_still_gives_the_model_paths_it_can_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    spec = make_spec(tmp_path).model_copy(update={"session_dir": "sessions/relative"})
    for number in range(130):
        (Path(spec.workdir) / f"f{number:03d}.txt").write_text("x", encoding="utf-8")
    llm = ScriptedLLM(
        [[call("glob", {"pattern": "*.txt"}), finish("tool_calls")], [say("listed"), finish()]]
    )
    session, events = await open_session(spec, llm)
    try:
        session.prompt("list the files")
        await events.wait_ended()
        text = events.of("tool_end")[0]["text"]
        output_dir = Path.cwd() / "sessions" / "relative" / "outputs"
        saved, = output_dir.glob("*.txt")
        assert saved.is_file()
        assert f"Full sorted result stored at: {saved}. " in text
    finally:
        await session.close()


async def test_start_fails_cleanly_for_a_missing_workdir(tmp_path: Path) -> None:
    spec = make_spec(tmp_path).model_copy(update={"workdir": str(tmp_path / "missing")})
    with pytest.raises(SessionError, match="is not a directory"):
        await open_session(spec, ScriptedLLM())


async def test_report_tool_ends_the_turn_and_emits_a_report_event(tmp_path: Path) -> None:
    received: list[dict] = []

    async def report(session_id: str, payload: dict) -> dict:
        received.append({"session": session_id, **payload})
        return {"message": "The user will be told."}

    llm = ScriptedLLM(
        [
            [call("report", {"status": "progress", "summary": "Half way."}), finish("tool_calls")],
            [call("report", {"status": "ready", "summary": "All done.", "delivery": "proactive"}, "call-2"), finish("tool_calls")],
        ]
    )
    session, events = await open_session(make_spec(tmp_path), llm, HostCallbacks(report=report))
    try:
        assert "report" in events.of("started")[0]["tools"]
        session.prompt("Do it.")
        ended = await events.wait_ended()
        assert ended["reason"] == "completed"
        # `progress` let the run continue; `ready` ended it without another request.
        assert len(llm.requests) == 2
        reports = events.of("report")
        assert [(r["status"], r["summary"], r["delivery"]) for r in reports] == [
            ("progress", "Half way.", None),
            ("ready", "All done.", "proactive"),
        ]
        assert received[1]["session"] == "s1" and received[1]["status"] == "ready"
        assert events.of("tool_end")[0]["text"] == "report delivered (progress). The user will be told."
    finally:
        await session.close()


async def test_permission_gate_blocks_what_needs_approval_without_an_approver(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    outside = tmp_path / "outside.txt"
    llm = ScriptedLLM(
        [
            [
                call("write", {"file_path": "inside.txt", "content": "ok"}, "c1", index=0),
                call("write", {"file_path": str(outside), "content": "no"}, "c2", index=1),
                finish("tool_calls"),
            ],
            [say("done"), finish()],
        ]
    )
    session, events = await open_session(spec, llm)
    try:
        session.prompt("write both")
        await events.wait_ended()
        inside, blocked = events.of("tool_end")
        assert inside["is_error"] is False
        assert (Path(spec.workdir) / "inside.txt").read_text(encoding="utf-8") == "ok"
        assert blocked["is_error"] is True
        assert "needs the user's approval" in blocked["text"]
        assert not outside.exists()
    finally:
        await session.close()


async def test_host_decides_permissions_when_it_offers_to(tmp_path: Path) -> None:
    spec = make_spec(tmp_path)
    outside = tmp_path / "outside.txt"
    asked: list[dict] = []

    async def decide(session_id: str, payload: dict) -> dict:
        del session_id
        asked.append(payload)
        return {"allow": True}

    llm = ScriptedLLM(
        [[call("write", {"file_path": str(outside), "content": "yes"}), finish("tool_calls")], [say("done"), finish()]]
    )
    session, events = await open_session(spec, llm, HostCallbacks(decide_permission=decide))
    try:
        session.prompt("write outside")
        await events.wait_ended()
        assert outside.read_text(encoding="utf-8") == "yes"
        assert asked == [
            {
                "tool": "write",
                "category": "outside_write",
                "path": str(outside),
                "command": None,
                "cwd": None,
                "workdir": spec.workdir,
                "default": "ask",
            }
        ]
    finally:
        await session.close()


async def test_reading_back_a_kept_result_is_not_reading_outside(tmp_path: Path) -> None:
    # A result too long for the context is kept in the session's own outputs,
    # and the model is told to read it there. That is not reading outside the
    # working directory, which asks the user first.
    spec = make_spec(tmp_path)
    kept = Path(spec.session_dir) / "outputs" / "1-pwsh.txt"
    kept.parent.mkdir(parents=True)
    kept.write_text("the whole listing", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("x", encoding="utf-8")
    asked: list[dict] = []

    async def decide(session_id: str, payload: dict) -> dict:
        del session_id
        asked.append(payload)
        return {"allow": True}

    llm = ScriptedLLM(
        [
            [call("read", {"file_path": str(kept)}), finish("tool_calls")],
            [call("read", {"file_path": str(elsewhere)}), finish("tool_calls")],
            [call("write", {"file_path": str(kept), "content": "changed"}), finish("tool_calls")],
            [say("done"), finish()],
        ]
    )
    session, events = await open_session(spec, llm, HostCallbacks(decide_permission=decide))
    try:
        session.prompt("read the kept listing")
        await events.wait_ended()
        # Writing there still counts as writing outside.
        assert [item["category"] for item in asked] == ["workdir_files", "outside_read", "outside_write"]
    finally:
        await session.close()


async def test_closing_stops_background_commands_before_it_waits_for_the_run(tmp_path: Path) -> None:
    hold = asyncio.Event()

    async def wait_forever() -> None:
        await hold.wait()

    llm = ScriptedLLM([[say("working"), wait_forever, finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    stop_jobs = session.jobs.close
    run_in_progress: list[bool] = []

    def recording() -> None:
        run_in_progress.append(session.running)
        stop_jobs()

    session.jobs.close = recording  # type: ignore[method-assign]
    try:
        session.prompt("take your time")
        await events.wait_for(lambda event: event["type"] == "text")
        await session.close()
    finally:
        hold.set()
    # Told to stop first thing, while the run was still there; and once more
    # after the run had ended, for anything it started while unwinding.
    assert run_in_progress == [True, False]
    assert events.of("ended")[-1]["reason"] == "closed"


async def test_abort_cancels_a_pending_host_question(tmp_path: Path) -> None:
    asked = asyncio.Event()
    cancelled = asyncio.Event()

    async def ask_user(session_id: str, payload: dict) -> dict:
        del session_id, payload
        asked.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {}

    llm = ScriptedLLM(
        [[call("ask_user_question", {"questions": [{"id": "q", "question": "Which?"}]}), finish("tool_calls")]]
    )
    session, events = await open_session(make_spec(tmp_path), llm, HostCallbacks(ask_user=ask_user))
    try:
        session.prompt("ask")
        await asyncio.wait_for(asked.wait(), 10)
        session.abort()
        ended = await events.wait_ended()
        assert ended["reason"] == "aborted"
        await asyncio.wait_for(cancelled.wait(), 10)
    finally:
        await session.close()


async def test_allow_all_helper_is_a_valid_permission_callback() -> None:
    assert await allow_all()("s", {}) == {"allow": True}


def _seeing_spec(tmp_path: Path, **overrides):  # noqa: ANN003, ANN202
    """A spec whose model is configured to see pictures, with one picture in its working directory."""
    from PIL import Image

    from nekopower.runtime.protocol import ModelConfig

    spec = make_spec(
        tmp_path, model=ModelConfig(model="fake-model", api_key="test-key", supports_images=True), **overrides
    )
    Image.new("RGB", (4, 4), (200, 30, 30)).save(Path(spec.workdir) / "shot.png", format="PNG")
    return spec


def _picture_count(request: list[dict]) -> int:
    return sum(
        1
        for message in request
        if isinstance(message["content"], list)
        for part in message["content"]
        if part["type"] == "image_url"
    )


async def test_a_model_that_refuses_pictures_is_reported_once_and_the_run_goes_on_without_them(
    tmp_path: Path,
) -> None:
    refusal = RuntimeError("Invalid content type. image_url is only supported by certain models.")
    llm = ScriptedLLM(
        [
            [call("read_image", {"file_path": "shot.png"}), finish("tool_calls")],
            # The request that carries the picture back is refused for it ...
            [refusal],
            # ... and answered when it comes again without.
            [call("read_image", {"file_path": "shot.png"}, "c2"), finish("tool_calls")],
            [say("Looked twice."), finish()],
        ]
    )
    session, events = await open_session(_seeing_spec(tmp_path), llm)
    try:
        assert "read_image" in events.of("started")[0]["tools"]

        session.prompt("look at shot.png, twice")
        ended = await events.wait_ended()

        assert (ended["reason"], ended["text"]) == ("completed", "Looked twice.")
        # One event, though two results with a picture followed the refusal.
        learned = events.of("model_capability")
        assert [(event["session_id"], event["supports_images"]) for event in learned] == [("s1", False)]
        # It is about the model, and says what the provider said: the host writes both down.
        assert (learned[0]["lasting"], learned[0]["reason"]) == (True, str(refusal))
        assert [_picture_count(request) for request in llm.requests] == [0, 1, 0, 0]
        # The refused request is not a failed response of the run.
        assert events.of("error") == []
        assert [event["is_error"] for event in events.of("tool_end")] == [False, False]
        assert [event["seq"] for event in events.events] == list(range(1, len(events.events) + 1))
    finally:
        await session.close()


async def test_a_model_that_takes_its_pictures_is_not_reported(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [[call("read_image", {"file_path": "shot.png"}), finish("tool_calls")], [say("A red square."), finish()]]
    )
    session, events = await open_session(_seeing_spec(tmp_path), llm)
    try:
        session.prompt("look at shot.png")
        await events.wait_ended()

        assert events.of("model_capability") == []
        assert [_picture_count(request) for request in llm.requests] == [0, 1]
    finally:
        await session.close()


def test_what_a_session_learned_about_its_model_is_an_event_of_the_protocol() -> None:
    from pydantic import ValidationError

    from nekopower.runtime import protocol

    event = protocol.ModelCapabilityEvent(session_id="s1", supports_images=False)
    event.seq = 7
    dumped = protocol.dump(event)

    assert dumped == {
        "type": "model_capability",
        "session_id": "s1",
        "seq": 7,
        "supports_images": False,
        "context_window": None,
        "reason": "",
        "lasting": True,
    }
    told = protocol.ModelCapabilityEvent(
        session_id="s1", supports_images=False, reason="This model does not support image input.", lasting=False
    )
    assert protocol.parse_event(protocol.dump(told)) == told
    assert protocol.parse_event(dumped) == event
    # A window the provider stated is told the same way, and says nothing about pictures.
    window = protocol.ModelCapabilityEvent(session_id="s1", context_window=32_768, reason="maximum context length")
    assert protocol.dump(window)["supports_images"] is None
    assert protocol.parse_event(protocol.dump(window)) == window
    # It says what was learned, or it is not this event.
    with pytest.raises(ValidationError):
        protocol.parse_event({"type": "model_capability", "session_id": "s1", "seq": 7})


async def test_the_image_pools_of_the_spec_reach_the_context_manager(tmp_path: Path) -> None:
    retention = {"computer": 3, "browser_take_screenshot": 3}
    pools = {"computer": "keyboard_mouse", "browser_take_screenshot": "browser"}

    pooled, _events = await open_session(make_spec(tmp_path, image_retention=retention, image_pools=pools), ScriptedLLM())
    plain, _events = await open_session(make_spec(tmp_path, "s2"), ScriptedLLM())
    try:
        assert (pooled.context.image_retention, pooled.context.image_pools) == (retention, pools)
        # Copies: what the session trims by cannot be changed through the spec afterwards.
        assert pooled.context.image_pools is not pooled.spec.image_pools
        assert (plain.context.image_retention, plain.context.image_pools) == ({}, {})
    finally:
        await pooled.close()
        await plain.close()


class _Refused(RuntimeError):
    """A provider error that carries the HTTP status it came with."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


async def test_pictures_refused_for_what_they_were_are_reported_as_this_sessions_only(tmp_path: Path) -> None:
    from PIL import Image

    said = "The image format image/png is not supported. " + "x" * 400
    llm = ScriptedLLM(
        [
            [call("read_image", {"file_path": "shot.png"}), finish("tool_calls")],
            # The request that carries the first picture back is refused for what the picture is ...
            [_Refused(said, 400)],
            # ... goes again without it, and the model looks at another picture,
            [call("read_image", {"file_path": "other.png"}, "c2"), finish("tool_calls")],
            # which is refused as well.
            [_Refused(said, 400)],
            [say("Saw neither."), finish()],
        ]
    )
    spec = _seeing_spec(tmp_path)
    Image.new("RGB", (4, 4), (30, 30, 200)).save(Path(spec.workdir) / "other.png", format="PNG")
    session, events = await open_session(spec, llm)
    try:
        session.prompt("look at both pictures")
        ended = await events.wait_ended()

        assert (ended["reason"], ended["text"]) == ("completed", "Saw neither.")
        # The first refusal took one picture out; the second ended the pictures of this session.
        assert [_picture_count(request) for request in llm.requests] == [0, 1, 0, 1, 0]
        (learned,) = events.of("model_capability")
        # Said of these pictures, not of the model: the host is told so, with what the provider said, shortened.
        assert (learned["supports_images"], learned["lasting"]) == (False, False)
        assert learned["reason"] == said[:300]
    finally:
        await session.close()


@pytest.mark.parametrize("sync_failures, told", [(1, ["saved"]), (9, [])])
async def test_an_entry_that_is_whole_in_the_file_is_said_to_be_saved_once_it_is_synced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync_failures: int, told: list[str]
) -> None:
    monkeypatch.setattr(session_module, "APPEND_RETRY_DELAYS", (0.01, 0.01))
    path = tmp_path / "transcript.jsonl"
    recorder = SessionRecorder(path)
    assert await recorder.read_all() == []
    append, sync = recorder._storage.append, recorder._storage.sync
    troubles = {"written and not synced": 1, "sync": sync_failures}
    synced: list[str] = []

    async def synced_late(entry: CustomEntry) -> None:
        await append(entry)
        if troubles["written and not synced"]:
            troubles["written and not synced"] -= 1
            raise OSError("could not sync")

    def failing_for_a_while() -> None:
        if troubles["sync"]:
            troubles["sync"] -= 1
            raise OSError("could not sync")
        sync()
        synced.append("synced")

    monkeypatch.setattr(recorder._storage, "append", synced_late)
    monkeypatch.setattr(recorder._storage, "sync", failing_for_a_while)
    said: list[str] = []
    recorder.link(CustomEntry(namespace="test", data={"label": "a"}), saved=lambda: said.append("saved"))
    await recorder.close()

    # Whole in the file since the first attempt. Whoever is told that it is saved takes it to
    # be on the disk: told once the sync that failed is made up for, and not at all when it
    # never is. Either way it is in the file once.
    assert said == told and synced == (["synced"] if told else [])
    assert [entry.data["label"] for entry in await SessionRecorder(path).read_all()] == ["a"]


async def test_a_text_no_person_wrote_does_not_end_a_wait_as_the_users_words_do(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    seen: list[bool] = []

    async def steered_meanwhile() -> None:
        session = holder["session"]
        # A note from another session arrives while the run is under way; then the user speaks.
        session.steer("A note from another task agent session.", human=False)
        seen.append(session.has_pending_user_steer())
        session.steer("And mind the tests.")
        seen.append(session.has_pending_user_steer())

    llm = ScriptedLLM([[steered_meanwhile, say("ok"), finish()], [say("ok"), finish()], [say("ok"), finish()]])
    session, events = await open_session(make_spec(tmp_path), llm)
    holder["session"] = session
    try:
        session.prompt("Start.")
        await events.wait_ended()
        # Both wait their turn in the queue; only the user's words end a wait for a job.
        assert seen == [False, True]
        assert "A note from another task agent session." in str(llm.requests[-1])
    finally:
        await session.close()
