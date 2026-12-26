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

"""The journal of a session, read and pushed as the agency reads it (``nekopower.host.journal``).

docs/design/nekopower-agency/03-session-journal-and-stream.md, section 13. A host
with the built-in runtime and scripted models does the work; what it wrote is read
back through ``NekoPowerHost.journal`` and the rows of the sessions, and followed
through the hub that pushes it. What it reads is held to the fixtures the agency's
own tests use (``frontend/plugin-manager/src/agency/fixtures``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from nekopower.host.ledger import JOURNAL_ONLY_EVENT_TYPES
from nekopower.host.runtimes import RUNTIME_BUILTIN
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish, say, think, usage
from tests.unit.nekopower.host_fakes import untold, wait_status, wait_until
from tests.unit.nekopower.test_host_dsh_wiring import Installation, _dispatch, _host, _report, hosts  # noqa: F401

FIXTURES = Path(__file__).resolve().parents[3] / "frontend" / "plugin-manager" / "src" / "agency" / "fixtures"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _builtin(hosts_: list[Any], tmp_path: Any, llm: Any) -> Any:
    return _host(hosts_, tmp_path, llm, Installation(), default=RUNTIME_BUILTIN)


async def _over(host: Any, commission_id: str) -> Any:
    done = await wait_status(host, commission_id, "done", "failed", "blocked")
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    await host.task_agents.settle()
    return done


def _thinks_says_and_looks() -> list[Any]:
    return [
        think("Look first, "), think("then say."), say("Hello "), say("there."),
        call("glob", {"pattern": "*.md"}), usage(100), finish("tool_calls"),
    ]


async def test_a_session_of_the_builtin_runtime_reads_back_with_its_thoughts_calls_and_use(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    page = await host.journal.page(done.session_id, before=None, limit=80)
    assert [entry["type"] for entry in page["entries"]] == ["turn", "brief", "thinking", "reply", "tool", "report"]
    assert page["before"] is None
    turn, brief, thought, reply, tool, report = page["entries"]
    # Of the two requests, the one the script says what it used of.
    assert (turn["end"], turn["usage"]) == ("done", {"requests": 1, "tokens": 110})
    assert (brief["from"], brief["text"]) == ("character", "tidy the notes")
    assert thought["text"] == "Look first, then say." and thought["ended_at"] is not None
    assert reply["text"] == "Hello there."
    assert (tool["call_id"], tool["tool_kind"], tool["state"], tool["subject"]) == ("call-1", "search", "ok", "*.md")
    assert report["status"] == "done"
    outline = await host.journal.outline(done.session_id)
    assert len(outline["turns"]) == 1 and outline["between"] == []
    assert outline["turns"][0]["kinds"] == {"thinking": 1, "search": 1}
    assert outline["turns"][0]["rev"] == max(entry["rev"] for entry in page["entries"])
    # What it read is what the agency's fixtures are made of, field for field.
    shown = {entry["type"]: set(entry) for entry in page["entries"]}
    for fixture in _fixture("journal-builtin")["entries"]:
        if fixture["type"] in shown:
            assert set(fixture) - shown[fixture["type"]] <= {"files", "links", "count", "exit_code", "detail", "reason", "code", "name", "child", "choice", "answer"}, fixture["type"]


@pytest.mark.parametrize("who", ["character", "user"])
async def test_what_it_is_given_and_told_is_there_before_anything_is_heard_of_it(hosts, tmp_path, who):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, *_report("ready", "weighed")]]))
    if who == "character":
        cid = await _dispatch(host, "weigh them")
    else:
        cid = await host.commission_in_session((await host.open_session("Lan", "Moving"))["session_id"], "weigh them")
    # Started, not in the queue: its first request has no answer yet.
    sid = (await wait_status(host, cid, "working")).session_id
    assert await host.tell(cid, "the kitchen first")
    briefs = lambda page: [(entry["from"], entry["text"], entry["turn"] is None) for entry in page["entries"] if entry["type"] == "brief"]  # noqa: E731
    page = await host.journal.page(sid, before=None, limit=80)
    assert not [entry for entry in page["entries"] if entry["type"] in ("turn", "notice")]
    assert briefs(page) == [(who, "weigh them", True), ("user", "the kitchen first", True)]
    gate.set()
    await _over(host, cid)
    assert briefs(await host.journal.page(sid, before=None, limit=80)) == [(who, "weigh them", False), ("user", "the kitchen first", False)]


async def test_what_was_handed_over_is_read_back_by_the_ids_its_files_are_asked_for_by(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent", session_id=sid)
    await host.ledger.transition(commission.id, "working")
    await host.ledger.append_event(commission.id, "turn_start", {})
    await host.ledger.append_event(commission.id, "report", {"status": "ready", "summary": "drawn"})
    before = (await host.journal.outline(sid))["cursor"]
    kept = [{"filename": "map.png", "mime": "image/png", "size_bytes": 7, "sha256": "cd" * 32, "path": str(tmp_path / "map.png")}]
    # As its end is written, with what it handed over (``Reporter.transition``).
    await host.ledger.transition(commission.id, "done", archive_artifacts=kept)
    (report,) = [entry for entry in (await host.journal.changes(sid, since=before, limit=80))["entries"] if entry["type"] == "report"]
    listed = (await host.commission_artifacts(commission.id))["items"]
    assert [(item["id"], item["name"], item["mime"], item["bytes"]) for item in report["artifacts"]] == [
        (item["artifact_id"], item["name"], item["mime"], item["size_bytes"]) for item in listed
    ]
    assert len(listed) == 1
    # Nobody else is told, and a page is not told where the file is.
    assert all("_made" not in event.payload for event in await host.ledger.events(commission.id))
    assert set(report["artifacts"][0]) == {"id", "name", "mime", "bytes"}


async def test_what_was_handed_over_with_each_end_can_be_had_as_long_as_its_file_is_there(hosts, tmp_path, monkeypatch):
    from PIL import Image

    from nekopower.host.media_artifacts import acollect_media_artifacts

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", route="task_agent", session_id=sid)
    outputs = Path(host.task_agents.session_dir_of(await host.ledger.get_session(sid))) / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    # As it is noted when its task agent is started.
    await host.ledger.update(commission.id, session_dir=str(outputs.parent))
    drawn: dict[str, bytes] = {}
    for name, became, color in (("map.png", "blocked", "red"), ("chart.png", "done", "blue")):
        Image.new("RGB", (8, 8), color).save(outputs / name)
        drawn[name] = (outputs / name).read_bytes()
        made = await acollect_media_artifacts(text="", explicit_paths=[str(outputs / name)], allowed_roots=[outputs])
        await host.ledger.transition(commission.id, "working")
        await host.ledger.append_event(commission.id, "turn_start", {})
        await host.ledger.append_event(commission.id, "report", {"status": "blocked" if became == "blocked" else "ready", "summary": name})
        await host.ledger.append_event(commission.id, "ended", {"reason": "done"})
        await host.ledger.transition(commission.id, became, archive_artifacts=made.to_payload_list())
    page = (await host.journal.page(sid, before=None, limit=80))["entries"]
    shown = [item for entry in page if entry["type"] == "report" for item in entry["artifacts"]]
    assert [item["name"] for item in shown] == ["map.png", "chart.png"]
    # Also once it was given to another session.
    other = await host.ledger.get_session((await host.open_session("Lan", "Packing"))["session_id"])
    for _ in range(2):
        for item in shown:
            found = await host.commission_artifact_content(commission.id, item["id"])
            assert found is not None and (found[0], found[1], found[2]) == (drawn[item["name"]], "image/png", item["name"]), item["name"]
        await host.ledger.update(commission.id, session_id=other.id, session_dir=str(host.task_agents.session_dir_of(other)))
    # What it handed over, asked for as such, is the last of it; and what never was is not made up.
    assert [item["name"] for item in (await host.commission_artifacts(commission.id))["items"]] == ["chart.png"]
    assert await host.commission_artifact_content(commission.id, "a0-0000000000000000") is None
    # The same picture once more, from another place: it is had from where it is still.
    (outputs / "again.png").write_bytes(drawn["map.png"])
    made = await acollect_media_artifacts(text="", explicit_paths=[str(outputs / "again.png")], allowed_roots=[outputs])
    await host.ledger.save_commission_full_result(commission.id, "x", artifacts=made.to_payload_list())
    # What it handed over last has it: the ends before are not gone through for every picture.
    with monkeypatch.context() as patched:
        patched.setattr(host, "_handed_over_before", None)
        assert (await host.commission_artifact_content(commission.id, shown[0]["id"]))[2] == "again.png"
    (outputs / "again.png").unlink()
    assert (await host.commission_artifact_content(commission.id, shown[0]["id"]))[2] == "map.png"
    # And the list says what the link in it comes to.
    assert [item["exists"] for item in (await host.commission_artifacts(commission.id))["items"]] == [True]
    # Another picture where the first one was: that is not what was handed over then.
    Image.new("RGB", (8, 8), "green").save(outputs / "map.png")
    assert await host.commission_artifact_content(commission.id, shown[0]["id"]) is None
    assert [item["exists"] for item in (await host.commission_artifacts(commission.id))["items"]] == [False]
    # However many of them are gone, the ends before are gone through once for a list.
    made = await acollect_media_artifacts(text="", explicit_paths=[str(outputs / name) for name in drawn], allowed_roots=[outputs])
    await host.ledger.save_commission_full_result(commission.id, "x", artifacts=made.to_payload_list())
    for name in drawn:
        (outputs / name).unlink()
    asked, look = [], host._handed_over_before
    monkeypatch.setattr(host, "_handed_over_before", lambda of: asked.append(of) or look(of))
    assert [item["exists"] for item in (await host.commission_artifacts(commission.id))["items"]] == [False, False]
    assert asked == [commission.id]


async def test_a_session_the_user_wants_at_the_top_says_so_wherever_it_is_listed(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    (first, second) = [(await host.ledger.create_session(name=name, lanlan_name="Lan", kind="single")).id for name in ("Moving", "Packing")]

    async def listed(**which: Any) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in (await host.sessions_listing(**which))["sessions"]}

    before = await listed()
    assert before[first]["pinned_at"] is None
    assert await host.pin_session(first, True) and await host.pin_session(second, True)
    rows = await listed()
    assert 0 < rows[first]["pinned_at"] <= rows[second]["pinned_at"] and rows[first]["rev"] > before[first]["rev"]
    # Once more is no change: it stays where it stands, and that is what is answered.
    assert (await host.pin_session(first, True))["session"] == rows[first] == (await listed())[first]
    assert not await host.pin_session("nobody", True)
    # What it answers is newer than what was told before it.
    early = (await listed())[second]
    taken = (await host.pin_session(second, False))["session"]
    assert taken["pinned_at"] is None and early["rev"] < taken["rev"] and taken == (await listed())[second]
    assert await host.pin_session(second, True)
    # Out of use for long it is put away as any, and is at the top all the same.
    past = host.ledger._clock() - 30 * 86400
    await host.ledger.run(lambda conn: conn.execute("UPDATE sessions SET last_active_at = ?", (past,)))
    rows = await listed()
    assert (rows[first]["archived"], rows[first]["pinned_at"] is not None) == (True, True)
    assert first in await listed(archived=True)
    # Put away by the user it is not, until it is recalled: also into a session of another kind of work.
    await host.ledger.dismiss_agent(first)
    assert first not in await listed() and (await listed(archived=True))[first]["pinned_at"] is None
    # Nor is one put there that is put away by now, as if it had been before: that it is not wanted there is taken.
    away = (await host.ledger.create_session(name="Away", lanlan_name="Lan", kind="single")).id
    assert await host.pin_session(away, True)
    await host.ledger.dismiss_agent(away)
    assert await host.pin_session(away, True) is None
    assert (await host.pin_session(away, False))["session"]["archived"] is True
    assert await host.pin_session(away, True) is None
    await host.ledger.recall_agent(away)
    assert (await listed())[away]["pinned_at"] is None
    made, _agent, recalled = await host.ledger.recall_agent(first, into={"kind": "single"})
    assert recalled and made.id != first
    rows = await listed()
    assert rows[made.id]["pinned_at"] is not None and rows[made.id]["archived"] is False
    # A page that has the session it was recalled out of still, or asked for that some time ago, is not listened to.
    assert await host.pin_session(first, False) is None
    assert (await listed())[made.id]["pinned_at"] == rows[made.id]["pinned_at"]
    assert await host.pin_session(made.id, False)
    assert (await listed())[made.id]["pinned_at"] is None


async def test_how_a_commission_stands_since_when_and_which_run_of_it_that_is_are_told_of_one_moment(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    ledger = host.ledger
    sid = (await ledger.create_session(name="Moving", lanlan_name="Lan", kind="single")).id
    commission, _made = await ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="x", user_text="x", source="console", route="task_agent", session_id=sid,
    )
    # Each it was in by turns, as the ledger has it.
    been: set[tuple[Any, ...]] = set()

    async def comes_to(status: str) -> None:
        assert (await ledger.transition(commission.id, status)).applied
        (last,) = await ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events WHERE commission_id = ? AND type = 'status'", (commission.id,)).fetchone())
        been.add((status, await ledger.run_of(commission.id), last))

    async def told(after: int) -> tuple[Any, ...]:
        """As the list tells it, where it is gone on with just before the list reads in the ledger for that time; ``""`` if it reads no more."""
        reads, run = 0, ledger.run

        async def reading(work: Any) -> Any:
            nonlocal reads
            reads += 1
            if reads == after:
                monkeypatch.setattr(ledger, "run", run)
                await comes_to("working")
            return await run(work)

        monkeypatch.setattr(ledger, "run", reading)
        (row,) = (await host.sessions_listing())["sessions"]
        monkeypatch.setattr(ledger, "run", run)
        return tuple(row["commission"][key] for key in ("status", "run", "status_rev")) if reads >= after else ("",)

    await comes_to("working")
    seen, after = set(), 0
    while True:
        await comes_to("failed")
        pair = await told(after := after + 1)
        if not pair[0]:
            break
        assert pair in been, after
        seen.add(pair[0])
    # (It was gone on with before that was read, and after it as well.)
    assert seen == {"working", "failed"}


async def test_one_is_not_told_as_stuck_without_the_changes_it_left(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    ledger = host.ledger
    sid = (await ledger.create_session(name="Moving", lanlan_name="Lan", kind="single")).id
    commission, _made = await ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="x", user_text="x", source="console", route="task_agent", session_id=sid,
    )
    path = str(tmp_path / "tree")

    async def nothing() -> None:
        return None

    # (There is no such directory: looking after what an earlier run left, the host would take it off the record.)
    monkeypatch.setattr(host, "_look_at_trees_left", nothing)
    await ledger.add_tree(id="t", project_dir=str(tmp_path), path=path, workdir=path, state="active", session_id=sid, commission_id=commission.id)
    seen, after, more = set(), 0, True
    while more:
        assert (await ledger.transition(commission.id, "working")).applied
        await ledger.update_tree("t", state="active")
        after, reads, run = after + 1, 0, ledger.run

        async def reading(work: Any) -> Any:
            nonlocal reads
            reads += 1
            if reads == after:
                # As a decision is left to the user (``_left_for_the_user``), just before the list reads in the ledger for that time.
                monkeypatch.setattr(ledger, "run", run)
                await ledger.update_tree("t", state="held")
                assert (await ledger.transition(commission.id, "blocked")).applied
            return await run(work)

        monkeypatch.setattr(ledger, "run", reading)
        (row,) = (await host.sessions_listing())["sessions"]
        monkeypatch.setattr(ledger, "run", run)
        if more := reads >= after:
            seen.add((row["commission"]["status"], row["commission"]["left_changes"]))
    # (That there are changes may be told a moment before.)
    assert ("blocked", False) not in seen and {("blocked", True), ("working", False)} <= seen
    # One that is stuck by its own word is stuck, whatever it left.
    await ledger.update_tree("t", state="unlanded", reason="stopped")
    assert (await ledger.transition(commission.id, "blocked")).applied
    (row,) = (await host.sessions_listing())["sessions"]
    assert (row["tree"], row["commission"]["status"], row["commission"]["left_changes"]) == ("unlanded", "blocked", False)
    # Of the session it is left all the same; the next one that is stuck there has none of its own.
    await ledger.update_tree("t", state="held", reason="ask")
    assert (await host.sessions_listing())["sessions"][0]["commission"]["left_changes"] is True
    following, _made = await ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="y", user_text="y", source="console", route="task_agent", session_id=sid,
    )
    assert (await ledger.transition(following.id, "blocked")).applied
    (row,) = (await host.sessions_listing())["sessions"]
    assert (row["tree"], row["commission"]["id"], row["commission"]["status"], row["commission"]["left_changes"]) == ("held", following.id, "blocked", False)


async def test_that_one_is_wanted_at_the_top_goes_with_it_and_not_to_the_one_it_is_merged_into(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    gone, stays = [
        (await host.ledger.create_session(name=name, lanlan_name="Lan", kind="line", project="house")).id for name in ("house/a", "house/b")
    ]

    async def pinned() -> dict[str, bool]:
        return {row["id"]: row["pinned_at"] is not None for row in (await host.sessions_listing())["sessions"]}

    assert await host.pin_session(gone, True)
    assert (await pinned())[gone] is True
    now, _was, _passed = await host.ledger.merge_agents(gone, stays)
    assert now is not None and await pinned() == {stays: False}
    # Asked for before that was heard of, it means neither.
    for wanted in (True, False):
        assert await host.pin_session(gone, wanted) is None
    assert await pinned() == {stays: False}


async def test_a_ledger_of_a_build_that_pinned_nothing_goes_on_with_all_it_has(hosts, tmp_path):
    from nekopower.host.ledger import _SCHEMA_VERSION, Ledger

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    path = host.paths.ledger_db()
    path.parent.mkdir(parents=True, exist_ok=True)
    earlier = Ledger(path)
    sid = (await earlier.create_session(name="Moving", lanlan_name="Lan", kind="single")).id
    told, _made = await earlier.create(
        lanlan_name="Lan", title="t", dispatch_text="the kitchen first", user_text="the kitchen first", source="console", route="task_agent", session_id=sid,
    )

    def as_it_was(conn: Any) -> None:
        conn.execute("ALTER TABLE agents DROP COLUMN pinned_at")
        conn.execute("PRAGMA user_version=25")

    await earlier.run(as_it_was)
    await earlier.close()
    (row,) = (await host.sessions_listing())["sessions"]
    assert (row["id"], row["name"], row["pinned_at"], row["commission"]["id"]) == (sid, "Moving", None, told.id)
    assert await host.pin_session(sid, True)
    assert (await host.sessions_listing())["sessions"][0]["pinned_at"] is not None
    assert [each["session"] for each in (await host.search_journals("kitchen"))["found"]] == [sid]
    assert await host.ledger.run(lambda conn: conn.execute("PRAGMA user_version").fetchone()[0]) == _SCHEMA_VERSION


async def test_the_rows_of_the_sessions_have_the_fields_of_the_fixture_and_say_how_new_they_are(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    listed = await host.sessions_listing()
    row = next(item for item in listed["sessions"] if item["id"] == done.session_id)
    assert set(_fixture("sessions")["sessions"][0]) <= set(row)
    assert set(_fixture("sessions")["sessions"][0]["commission"]) <= set(row["commission"])
    assert row["unread"] is True and row["cursor"] > 0 and row["read_cursor"] == 0
    assert listed["cursor"] >= row["rev"] >= row["cursor"]
    assert row["commission"]["run"] == (await host.ledger.events(done.id))[0].seq or row["commission"]["run"] > 0
    # Read to the end: nothing unread any more, and the row is newer for it.
    assert await host.mark_read(done.session_id, row["cursor"])
    again = next(item for item in (await host.sessions_listing())["sessions"] if item["id"] == done.session_id)
    assert again["unread"] is False and again["rev"] > row["rev"] and again["read_cursor"] == row["cursor"]
    # Never back.
    assert await host.mark_read(done.session_id, 1)
    assert (await host.ledger.get_session(done.session_id)).read_cursor == row["cursor"]


async def test_a_row_tells_how_the_copy_its_session_left_stands_on_the_board_or_off_it(hosts, tmp_path):
    from nekopower.host.journal import listing

    host = _builtin(hosts, tmp_path, ScriptedLLM([_report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    sid, agent = done.session_id, (await host.ledger.get_session(done.session_id)).agent_id
    now = host.ledger._clock()

    async def told(*, archived: bool = False) -> Any:
        listed = next(item for item in (await host.sessions_listing(archived=archived))["sessions"] if item["id"] == sid)
        by_id = (await listing.rows(host, [sid]))[sid]
        assert by_id["tree"] == listed["tree"] and by_id["archived"] is archived
        on_board = sid in {card["id"] for card, _project in listing._board_cards(await host.board(None, None, None))}
        return listed["tree"], on_board

    async def last_used(days: float, *, recalled: float | None = None) -> None:
        at = None if recalled is None else now - recalled * 86400.0
        await host.ledger.run(
            lambda conn: (
                conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (now - days * 86400.0, sid)),
                conn.execute("UPDATE agents SET recalled_at = ? WHERE id = ?", (at, agent)),
            )
            and None
        )

    assert await told() == (None, True)
    for tree_id, state in (("t1", "kept"), ("t2", "pr_open"), ("t3", "discarding")):
        path = str(tmp_path / tree_id)
        await host.ledger.add_tree(id=tree_id, project_dir=str(tmp_path), path=path, workdir=path, state=state, session_id=sid)
    # Of several the one that is to be seen to first.
    assert await told() == ("pr_open", True)
    await host.ledger.update_tree("t2", state="discarding")
    assert await told() == ("kept", True)
    # At rest and on the board no more, put away, and recalled from there.
    await last_used(4)
    assert await told() == ("kept", False)
    await last_used(8)
    assert await told(archived=True) == ("kept", False)
    await last_used(8, recalled=4)
    assert await told() == ("kept", False)


async def test_a_session_that_never_took_work_is_newer_once_renamed_and_its_row_is_on_record(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    made = await host.open_session("Lan", "Shop site")
    sid = made["session_id"]
    before = (await host.sessions_listing())["sessions"]
    row = next(item for item in before if item["id"] == sid)
    await host.ledger.rename_agent(sid, "Shop cat")
    after = next(item for item in (await host.sessions_listing())["sessions"] if item["id"] == sid)
    assert after["name"] == "Shop cat" and after["rev"] > row["rev"]
    # Of no journal: its cursor stays where it was (nothing new to read).
    assert after["cursor"] == row["cursor"] == 0


async def test_work_handed_to_a_session_in_the_agency_is_hers_to_find_and_told_by_nobody(hosts, tmp_path):
    llm = ScriptedLLM([[say("On it."), *_report("ready", "sorted")]])
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    cid = await host.commission_in_session(sid, "sort the list by weight")
    commission = await host.ledger.get(cid)
    assert (commission.source, commission.delivery, commission.session_id) == ("console", "silent", sid)
    assert commission.title == "sort the list by weight" and commission.lanlan_name == "Lan"
    # Hers: among what she is asked about.
    assert cid in {item.id for item in await host.ledger.select(lanlan_name="Lan")}
    await _over(host, cid)
    brief = next(entry for entry in (await host.journal.page(sid, before=None, limit=80))["entries"] if entry["type"] == "brief")
    assert (brief["from"], brief["human"], brief["text"]) == ("user", True, "sort the list by weight")


async def test_work_is_not_handed_to_a_session_that_is_at_something(hosts, tmp_path):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, say("done"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    first = await host.commission_in_session(sid, "one")
    await wait_status(host, first, "working")
    try:
        await host.commission_in_session(sid, "two")
    except ValueError as exc:
        assert str(exc) == "session_busy"
    else:
        raise AssertionError("a busy session took more work")
    finally:
        gate.set()
    try:
        await host.commission_in_session("no-such-session", "x")
    except LookupError:
        pass
    else:
        raise AssertionError("a session not on record took work")


async def test_a_long_text_is_kept_whole_and_read_back_by_its_row_and_by_nobody_else(hosts, tmp_path):
    content = "line of the list\n" * 500
    llm = ScriptedLLM([[call("write", {"file_path": "big.txt", "content": content}), finish("tool_calls")], _report("ready", "w")])
    host = _builtin(hosts, tmp_path, llm)
    done = await _over(host, await _dispatch(host, "write the list"))
    tool = next(entry for entry in (await host.journal.page(done.session_id, before=None, limit=80))["entries"] if entry["type"] == "tool")
    ref = tool["args_full"]
    assert ref is not None and ref["field"] == "args" and ref["size"] > 4000 and len(tool["args"]) <= 4000
    await wait_until(lambda: _kept(host, done, ref), what="the whole being written")
    whole = await host.journal.content(done.session_id, ref["commission"], ref["seq"], "args", 0)
    assert whole is not None and whole["size"] == ref["size"]
    assert json.loads(whole["text"] if whole["next"] is None else whole["text"] + "")["content"] == content
    other = (await host.open_session("Lan", "Other"))["session_id"]
    assert await host.journal.content(other, ref["commission"], ref["seq"], "args", 0) is None
    assert await host.journal.content(done.session_id, ref["commission"], ref["seq"], "../../x", 0) is None


async def _kept(host: Any, done: Any, ref: dict[str, Any]) -> bool:
    return await host.journal.content(done.session_id, ref["commission"], ref["seq"], "args", 0) is not None


async def test_since_gives_what_changed_and_never_parts_one_row(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    everything = await host.journal.changes(done.session_id, since=0, limit=500)
    assert everything["next"] is None
    revs = [entry["rev"] for entry in everything["entries"]]
    assert revs == sorted(revs)
    since, seen = 0, []
    while since is not None:
        page = await host.journal.changes(done.session_id, since=since, limit=1)
        seen.extend(page["entries"])
        assert page["next"] is None or page["next"] > since
        since = page["next"]
    assert sorted(entry["id"] for entry in seen) == sorted(entry["id"] for entry in everything["entries"])
    # Pages back: what begins at one row is never parted either.
    before, pages = None, []
    while True:
        page = await host.journal.page(done.session_id, before=before, limit=1)
        pages.append(page["entries"])
        if page["before"] is None:
            break
        assert before is None or page["before"] < before
        before = page["before"]
    assert sorted(entry["id"] for chunk in pages for entry in chunk) == sorted(entry["id"] for entry in everything["entries"])


async def test_the_old_readers_of_a_commission_never_see_the_rows_of_the_journal(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    events = await host.ledger.events(done.id)
    assert not {event.type for event in events} & set(JOURNAL_ONLY_EVENT_TYPES)
    # They were written all the same.
    written = await host.ledger.run(
        lambda conn: {row[0] for row in conn.execute("SELECT type FROM events WHERE commission_id = ?", (done.id,))}
    )
    assert {"turn_start", "reply_start", "thinking", "thinking_end"} <= written
    calls = await host.ledger.latest_tool_calls(done.id)
    assert [item["tool_name"] for item in calls] == ["report", "glob"]


def test_what_the_builtin_runtime_puts_out_is_as_it_was_where_nothing_new_is_said():
    from nekopower.runtime import protocol

    assert set(protocol.dump(protocol.ToolStartEvent(session_id="s", tool_call_id="a", tool_name="read"))) == {
        "type", "session_id", "seq", "tool_call_id", "tool_name", "args",
    }
    assert set(protocol.dump(protocol.ToolEndEvent(session_id="s", tool_call_id="a", tool_name="read", is_error=False, text=""))) == {
        "type", "session_id", "seq", "tool_call_id", "tool_name", "is_error", "text",
    }
    assert set(protocol.dump(protocol.CompactedEvent(session_id="s"))) == {
        "type", "session_id", "seq", "count", "tokens_before", "staged",
    }
    told = protocol.dump(protocol.ToolStartEvent(session_id="s", tool_call_id="a", tool_name="x", tool_kind="edit", title="t"))
    assert (told["tool_kind"], told["title"]) == ("edit", "t")
    assert protocol.parse_event({"type": "thinking", "session_id": "s", "delta": "hm"}).delta == "hm"
    assert protocol.parse_event({"type": "plan", "session_id": "s", "steps": [{"text": "a"}]}).steps[0].status == "pending"
    assert protocol.parse_event({"type": "notice", "session_id": "s", "code": "helpers"}).level == "info"


async def test_what_changes_is_pushed_numbered_by_its_row_and_told_again_to_one_that_comes_back(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    hub = await host.journal_hub()
    listener = await hub.connect([], None)
    cid = await _dispatch(host, "tidy the notes")
    done = await _over(host, cid)
    await wait_until(lambda: _caught_up(host, hub), what="the hub catching up")
    listener_for = await hub.connect([done.session_id], 0)
    notes = []
    while not listener_for.queue.empty():
        notes.append(listener_for.queue.get_nowait())
    items = [note for note in notes if note.event == "item"]
    assert {note.data["entry"]["type"] for note in items} >= {"turn", "brief", "thinking", "reply", "tool", "report"}
    # Of the notes of one row only the last is numbered, and the numbers only grow.
    numbered = [note.row for note in notes if note.row is not None]
    assert numbered == sorted(numbered) and len(numbered) == len(set(numbered))
    for at, note in enumerate(notes[:-1]):
        if note.row is None:
            assert any(later.row is not None for later in notes[at + 1 :])
    assert any(note.event == "sessions" for note in notes)
    # One that follows no session is told no entries; every one is told of the sessions.
    told_all = []
    while not listener.queue.empty():
        told_all.append(listener.queue.get_nowait())
    assert not [note for note in told_all if note.event == "item"]
    assert [note for note in told_all if note.event == "sessions"]
    # Back from the middle of a row: that row is told again whole.
    middle = numbered[len(numbered) // 2]
    back = await hub.connect([done.session_id], middle - 1)
    again = []
    while not back.queue.empty():
        again.append(back.queue.get_nowait())
    assert again and again[-1].row == numbered[-1]
    # Back from before what is kept: told it missed something.
    hub._forgotten = middle
    gone = await hub.connect([done.session_id], 1)
    assert gone.queue.get_nowait().event == "gap"


async def _caught_up(host: Any, hub: Any) -> bool:
    top = await host.ledger.run(lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]))
    return hub.last >= top


async def test_a_piece_of_a_reply_is_pushed_as_it_is_said_with_where_it_goes(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[think("hm"), say("Hello "), say("🐱 there."), finish()]]))
    hub = await host.journal_hub()
    pieces: list[dict[str, Any]] = []
    original = hub.delta
    hub.delta = lambda data: (pieces.append(data), original(data))  # type: ignore[method-assign]
    await hub.connect([], None)
    done = await _over(host, await _dispatch(host, "say hello"))
    replies = [piece for piece in pieces if piece["type"] == "reply"]
    assert [(piece["offset"], piece["text"]) for piece in replies] == [(0, "Hello "), (6, "🐱 there.")]
    entry = next(item for item in (await host.journal.page(done.session_id, before=None, limit=50))["entries"] if item["type"] == "reply")
    assert {piece["entry"] for piece in replies} == {entry["id"]}
    assert all(piece["session"] == done.session_id and piece["commission"] == done.id for piece in pieces)
    thought = next(piece for piece in pieces if piece["type"] == "thinking")
    assert thought["turn"] is not None and thought["turn"].startswith(done.id + "/")


async def test_a_stuck_commission_taken_up_by_the_builtin_one_brings_a_new_turn_after_the_outline_was_read(hosts, tmp_path):
    installation = Installation()
    host = _host(hosts, tmp_path, ScriptedLLM([[say("done here"), finish()]]), installation, default=RUNTIME_BUILTIN)
    sid = (await host.open_session("Lan", "Moving", runtime="dsh"))["session_id"]
    # Asked for by name, and gone by the time it is given work.
    installation.is_installed = False
    cid = await host.commission_in_session(sid, "sort it by weight")
    await wait_status(host, cid, "blocked")
    await wait_until(lambda: not host.task_agents.running, what="the session being released")
    first = await host.journal.outline(sid)
    (stuck,) = first["turns"]
    assert stuck["end"] == "blocked" and stuck["brief"] == "sort it by weight"
    turn = next(entry for entry in (await host.journal.page(sid, before=None, limit=50))["entries"] if entry["type"] == "turn")
    assert turn["code"] == "runtime_not_installed"
    row = next(item for item in (await host.sessions_listing())["sessions"] if item["id"] == sid)
    assert row["commission"]["stuck_on_runtime"]["code"] == "runtime_not_installed" and row["last_failed"] is True
    assert await host.give_to_builtin(cid)
    await _over(host, cid)
    again = await host.journal.outline(sid)
    assert len(again["turns"]) == 2 and again["turns"][1]["end"] == "done"
    assert again["turns"][1]["rev"] > stuck["rev"]
    changed = await host.journal.changes(sid, since=stuck["rev"], limit=100)
    assert {entry["turn"] for entry in changed["entries"]} >= {again["turns"][1]["turn"]}


async def test_a_question_answered_is_told_to_every_connection_before_the_row_of_its_session(hosts, tmp_path):
    questions = [{"id": "q1", "question": "Which folder?", "options": [{"label": "Desktop"}, {"label": "Downloads"}]}]
    llm = ScriptedLLM([[call("ask_user_question", {"questions": questions}, "call-q"), finish("tool_calls")], [say("ok"), finish()]])
    host = _builtin(hosts, tmp_path, llm)
    hub = await host.journal_hub()
    one, other = await hub.connect([], None), await hub.connect([], None)
    cid = await _dispatch(host, "tidy the desktop")
    asking = await wait_status(host, cid, "waiting_user")
    # Answered after the pages were told it was put (one answered before that is told as answered alone).
    await wait_until(lambda: _caught_up(host, hub), what="the hub catching up")
    assert await host.answer(cid, "", choice=None, question_id=asking.question()["id"], selected={"q1": ["Desktop"]})
    await _over(host, cid)
    await wait_until(lambda: _caught_up(host, hub), what="the hub catching up")
    for listener in (one, other):
        notes = []
        while not listener.queue.empty():
            notes.append(listener.queue.get_nowait())
        asks = [note for note in notes if note.event == "ask"]
        assert [note.data["state"] for note in asks][:2] == ["open", "answered"], [note.data for note in asks]
        assert asks[0].data["ask"]["id"] == asking.question()["id"]
        # Before the row of its session that has it no more.
        over = notes.index(asks[1])
        later = [note for note in notes[over:] if note.event == "sessions"]
        assert later and all(row["ask"] is None for row in later[0].data["sessions"] if row["id"] == asking.session_id)


def test_a_connection_too_slow_to_take_what_is_told_is_told_it_missed_something():
    from nekopower.host.journal.stream import QUEUE, Listener, Note

    async def go() -> None:
        listener = Listener(frozenset({"s"}))
        for at in range(QUEUE + 5):
            listener.put(Note("item", {"session": "s", "entry": {}}, at + 1, "s"))
        assert listener.missed
        told = await listener.next(0.1)
        assert told is not None and told.event == "gap" and listener.queue.empty()
        listener.put(Note("delta", {"session": "other"}, None, "other"))
        assert listener.queue.empty()

    asyncio.run(go())


async def test_what_a_runtime_of_another_kind_says_of_itself_is_heard_out(tmp_path, monkeypatch):
    """A runtime that says the kind of its calls, what they changed, its plan and its notices: as an ACP one will."""
    from nekopower import runtime_drivers
    from tests.unit.nekopower.test_host_third_runtime import Third

    class Saying(Third):
        def create(self, on_event: Any, host: Any) -> Any:
            def said(event: dict[str, Any]) -> None:
                kind = event.get("type")
                if kind == "tool_start":
                    event = {**event, "tool_kind": "edit", "title": "Edit the header", "locations": [{"path": "a.html", "line": 3}]}
                elif kind == "tool_end":
                    event = {
                        **event, "exit_code": 0,
                        "files": [{"path": "a.html", "status": "modified", "added": 2, "deleted": 1, "patch": "@@ -1 +1,2 @@"}],
                    }
                elif kind == "text":
                    sid = event["session_id"]
                    on_event({"type": "plan", "session_id": sid, "seq": 0, "steps": [{"text": "edit", "status": "in_progress"}]})
                    on_event({"type": "notice", "session_id": sid, "seq": 0, "code": "mode_changed", "level": "warn", "params": {"mode": "auto"}})
                on_event(event)

            return super().create(said, host)

    llm = ScriptedLLM([[say("Fixing."), call("glob", {"pattern": "*.html"}), finish("tool_calls")], _report("ready", "fixed")])
    third = Saying(lambda spec: llm)
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), third))
    made: list[Any] = []
    host = _host(made, tmp_path, llm, Installation(), default=RUNTIME_BUILTIN)
    try:
        sid = (await host.open_session("Lan", "Shop site", runtime="third"))["session_id"]
        cid = await host.commission_in_session(sid, "fix the header")
        done = await _over(host, cid)
        assert done.runtime == "third"
        entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
        plan = next(entry for entry in entries if entry["type"] == "plan")
        assert plan["steps"] == [{"text": "edit", "status": "in_progress"}]
        notice = next(entry for entry in entries if entry["type"] == "notice")
        assert (notice["code"], notice["level"], notice["params"]) == ("mode_changed", "warn", {"mode": "auto"})
        tool = next(entry for entry in entries if entry["type"] == "tool")
        assert (tool["tool_kind"], tool["subject"], tool["exit_code"]) == ("edit", "Edit the header", 0)
        assert tool["files"] == [{"path": "a.html", "status": "modified", "added": 2, "deleted": 1, "patch": "@@ -1 +1,2 @@"}]
        # Nothing of it reaches what reads the commission otherwise.
        assert not {event.type for event in await host.ledger.events(cid)} & {"plan", "notice"}
    finally:
        for each in made:
            await each.shutdown()


async def test_what_an_agent_over_acp_does_is_in_the_journal_of_its_session(hosts, tmp_path, monkeypatch):
    """The generic ACP driver and the journal together: what the agent thinks, plans, does and says, as one turn."""
    from tests.unit.nekopower.test_acp_work_limit import _fake_kind

    plan = [{"content": "look", "status": "completed", "priority": "medium"}, {"content": "edit", "status": "in_progress", "priority": "medium"}]
    edit = {"kind": "edit", "title": "Edit the header", "name": "edit", "locations": ["a.html"], "rawInput": {}, "ask": False}
    steps = ["think hm", "plan " + json.dumps(plan), "call " + json.dumps(edit), "say The header is fixed."]
    _fake_kind(tmp_path, monkeypatch, FAKE_ACP_STEPS=json.dumps(steps))
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Shop site", runtime="fake"))["session_id"]
    cid = await host.commission_in_session(sid, "fix the header")
    done = await _over(host, cid)
    assert (done.status, done.runtime) == ("done", "fake")
    entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
    [turn] = [entry for entry in entries if entry["type"] == "turn"]
    assert turn["end"] == "done" and {entry["turn"] for entry in entries} == {turn["id"]}
    by_type = {entry["type"]: entry for entry in entries}
    assert by_type["brief"]["text"] == "fix the header" and by_type["brief"]["from"] == "user"
    assert by_type["thinking"]["text"] == "hm" and by_type["thinking"]["ended_at"] is not None
    assert [step["status"] for step in by_type["plan"]["steps"]] == ["completed", "in_progress"]
    assert (by_type["tool"]["tool_kind"], by_type["tool"]["state"], by_type["tool"]["subject"]) == ("edit", "ok", "Edit the header")
    assert "The header is fixed." in by_type["reply"]["text"]
    # Read in the order it was done.
    order = [entry["type"] for entry in entries]
    assert order[:2] == ["turn", "brief"] and order.index("thinking") < order.index("tool") < order.index("reply")


async def test_work_handed_in_the_agency_is_among_what_she_is_told_is_under_way_as_a_new_session_begins(hosts, tmp_path):
    """03 section 12: counted in, one line each, so that she says nothing that does not fit what is going on.

    The owner decides whether it is (see the description of the pull request); were it not,
    ``TaskBrain.brief`` would leave out the source ``console``, and this would say so.
    """
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, say("ok"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    cid = await host.commission_in_session(sid, "sort the list by weight")
    await wait_status(host, cid, "working")
    try:
        lines = await host.brief(lanlan_name="Lan", lang="en")
        assert lines == ["- [in progress] sort the list by weight"]
    finally:
        gate.set()



async def test_while_nobody_is_connected_nothing_is_read_or_made_and_who_comes_back_is_told_to_read_anew(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import reader, stream

    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    hub = await host.journal_hub()
    seen = await hub.connect([], None)
    hub.disconnect(seen)
    read: list[int] = []
    made: list[str] = []
    rows_after, normalize = stream._rows_after, reader.normalize
    monkeypatch.setattr(stream, "_rows_after", lambda conn, since: (read.append(since), rows_after(conn, since))[1])
    monkeypatch.setattr(reader, "normalize", lambda facts, *rest: (made.append(facts.id), normalize(facts, *rest))[1])
    last = hub.last
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    await asyncio.sleep(stream.GATHER_SECONDS * 3)
    # Rows were written, and nobody read or made anything of them.
    assert read == [] and made == [] and hub.last == last
    # A page that comes back with the number it had is told it missed something; one that is new begins now.
    back = await hub.connect([done.session_id], last)
    assert back.queue.get_nowait().event == "gap"
    assert hub.last > last


async def test_a_session_of_one_commission_off_the_board_and_not_yet_put_away_is_listed_at_rest(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    sid = done.session_id
    # Four days on: off the board (three), not put away (seven).
    four_days_ago = host.ledger._clock() - 4 * 86400.0
    await host.ledger.run(lambda conn: conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (four_days_ago, sid)))
    board = await host.board(None, None, None)
    assert sid not in {card["id"] for card in board["loose"]}
    assert sid not in {item["session_id"] for item in (await host.library())["familiars"]}
    row = next(item for item in (await host.sessions_listing())["sessions"] if item["id"] == sid)
    assert row["state"] in ("idle", "asleep") and row["archived"] is False and row["name"]
    # Eight days on: put away, and listed there instead.
    eight_days_ago = host.ledger._clock() - 8 * 86400.0
    await host.ledger.run(lambda conn: conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (eight_days_ago, sid)))
    assert sid not in {item["id"] for item in (await host.sessions_listing())["sessions"]}
    assert sid in {item["id"] for item in (await host.sessions_listing(archived=True))["sessions"]}


async def test_what_is_kept_bounds_what_is_kept_and_never_what_is_answered(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import reader

    monkeypatch.setattr(reader, "_KEPT", 1)
    llm = ScriptedLLM([[say("one"), finish()], [say("two"), finish()]])
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    await _over(host, await host.commission_in_session(sid, "first"))
    await _over(host, await host.commission_in_session(sid, "second"))
    outline = await host.journal.outline(sid)
    assert [turn["brief"] for turn in outline["turns"]] == ["first", "second"]
    entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
    replies = [entry["text"] for entry in entries if entry["type"] == "reply"]
    assert replies == ["one", "two"]


async def test_of_two_things_handed_to_an_idle_session_at_once_one_is_taken(hosts, tmp_path):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, say("ok"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    try:
        told = await asyncio.gather(
            host.commission_in_session(sid, "one"), host.commission_in_session(sid, "two"), return_exceptions=True
        )
    finally:
        gate.set()
    taken = [item for item in told if isinstance(item, str)]
    refused = [item for item in told if isinstance(item, ValueError)]
    assert len(taken) == 1 and [str(item) for item in refused] == ["session_busy"]
    assert len(await host.ledger.select(session_id=sid)) == 1


async def test_a_session_put_away_says_its_kind_and_is_pushed_by_its_id(hosts, tmp_path):
    from nekopower.host.journal import listing

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Shop site", runtime="dsh"))["session_id"]
    await host.ledger.dismiss_agent(sid)
    put_away = await host.sessions_listing(archived=True)
    row = next(item for item in put_away["sessions"] if item["id"] == sid)
    assert row["archived"] is True and row["runtime"] == "dsh"
    assert row["rev"] <= put_away["cursor"]
    pushed = await listing.rows(host, [sid])
    assert pushed[sid]["archived"] is True and pushed[sid]["runtime"] == "dsh" and pushed[sid]["name"] == row["name"]


async def test_a_long_text_of_wide_characters_is_kept_whole_where_its_preview_is_cut(hosts, tmp_path):
    content = "🐱" * 2500  # 2500 characters, 5000 of what a page counts
    llm = ScriptedLLM([[call("write", {"file_path": "cats.txt", "content": content}), finish("tool_calls")], _report("ready", "w")])
    host = _builtin(hosts, tmp_path, llm)
    done = await _over(host, await _dispatch(host, "write cats"))
    tool = next(entry for entry in (await host.journal.page(done.session_id, before=None, limit=50))["entries"] if entry["type"] == "tool")
    assert tool["args_full"] is not None and tool["args_full"]["size"] > 5000
    # What the row keeps for the journal alone is not handed to whoever else reads the events.
    assert not [key for event in await host.ledger.events(done.id) for key in event.payload if key.startswith("_")]


async def test_what_a_row_keeps_for_the_journal_alone_is_left_out_for_other_readers(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    cid = (await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch"))[0].id
    own = {"_tail": "the end", "_full": {"result": 9000}, "_subject": "a", "_detail": "b", "_steps": [], "_after": 5}
    before = {"tool_call_id": "a", "tool_name": "bash", "is_error": False, "text": "the beginning"}
    await host.ledger.append_event(cid, "tool_end", {**before, **own})
    [event] = [event for event in await host.ledger.events(cid) if event.type == "tool_end"]
    assert event.payload == before
    # The page of events of a commission, of the console: likewise.
    [shown] = [item for item in (await host.commission_events(cid))["items"] if item["kind"] == "tool_end"]
    assert shown["payload"] == before


def test_a_long_plan_stays_a_plan_in_its_row():
    from nekopower.host.task_agents.runtime_events import RuntimeEventsMixin

    steps = [{"text": f"step {at} " + "x" * 80, "status": "pending"} for at in range(100)]
    row = RuntimeEventsMixin._compact({"type": "plan", "session_id": "s", "steps": steps})
    assert isinstance(row["steps"], list) and len(row["steps"]) == 100 and row["steps"][0]["status"] == "pending"


async def test_a_messenger_session_is_pushed_no_more_than_it_is_listed(hosts, tmp_path):
    from nekopower.host.journal import listing
    from nekopower.host.ledger import SESSION_KIND_DIALOGUE

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    made = await host.ledger.create_session(name="Messenger", lanlan_name="Lan", kind=SESSION_KIND_DIALOGUE, status="idle")
    await host.ledger.update_session(made.id, status="closed")
    assert made.id not in {row["id"] for row in (await host.sessions_listing())["sessions"]}
    assert await listing.rows(host, [made.id]) == {}


async def test_a_session_whose_record_is_cleared_and_what_a_thread_writes_is_told_as_any(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    told: list[int] = []
    unsubscribe = host.ledger.subscribe_rows(lambda: told.append(1))
    try:
        await host.ledger.mark_session_cleared(sid)
        await asyncio.sleep(0)
        assert told
        changed = await host.ledger.run(
            lambda conn: [row[0] for row in conn.execute("SELECT payload FROM events WHERE commission_id = ? AND type = 'session_changed'", (f"session:{sid}",))]
        )
        assert any("status" in payload for payload in changed)
        told.clear()
        # Written on the ledger's thread without the loop waiting on it (``run_sync``): told all the same.
        await asyncio.to_thread(lambda: host.ledger.run_sync(lambda conn: host.ledger._session_changed(conn, sid, "name")))
        await wait_until(lambda: bool(told), what="the rows written being told")
    finally:
        unsubscribe()


async def test_a_call_whose_arguments_are_too_long_for_its_row_still_says_what_it_is_about(hosts, tmp_path):
    big = "x" * 5000
    todos = [{"content": f"step {at} " + "y" * 200, "status": "pending"} for at in range(25)]
    llm = ScriptedLLM(
        [
            [
                call("write", {"file_path": "a.txt", "content": big}, "c1", index=0),
                call("write", {"file_path": "b.txt", "content": big}, "c2", index=1),
                call("write", {"file_path": "s.txt", "content": "short"}, "c3", index=2),
                call("todo_write", {"todos": todos}, "c4", index=3),
                finish("tool_calls"),
            ],
            _report("ready", "written"),
        ]
    )
    host = _builtin(hosts, tmp_path, llm)
    done = await _over(host, await _dispatch(host, "write three files"))
    entries = (await host.journal.page(done.session_id, before=None, limit=50))["entries"]
    writes = [entry for entry in entries if entry["type"] == "tool" and entry["tool"] == "write"]
    assert [entry["subject"] for entry in writes] == ["a.txt", "b.txt", "s.txt"]
    assert all(entry.get("files") for entry in writes)
    plan = next(entry for entry in entries if entry["type"] == "plan")
    assert len(plan["steps"]) == 25 and plan["steps"][0]["text"].startswith("step 0")
    outline = (await host.journal.outline(done.session_id))["turns"][0]
    assert outline["kinds"]["write"] == 3 and outline["files_changed"] == 3


async def test_a_leader_whose_record_was_cleared_is_handed_work_and_starts_over(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("again"), finish()]]))
    leader = await host.ledger.create_session(name="Boss", lanlan_name="Lan", kind="project", project="Moving", status="closed")
    await host.ledger.mark_session_cleared(leader.id)
    cleared = await host.ledger.get_session(leader.id)
    assert cleared.status == "cleared" and await host.ledger.session_alive(cleared)
    cid = await host.commission_in_session(leader.id, "go on")
    assert (await host.ledger.get(cid)).session_id == leader.id


async def test_what_fails_as_it_is_handed_over_is_put_down_and_leaves_the_session_free(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("ok"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    original = host.task_agents.submit

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the ledger could not be read")

    monkeypatch.setattr(host.task_agents, "submit", broken)
    try:
        await host.commission_in_session(sid, "one")
    except RuntimeError:
        pass
    else:
        raise AssertionError("a failure to hand it over was taken for success")
    (first,) = await host.ledger.select(session_id=sid)
    assert first.status == "failed"
    monkeypatch.setattr(host.task_agents, "submit", original)
    second = await host.commission_in_session(sid, "two")
    await _over(host, second)


async def test_a_session_recalled_lately_is_listed_at_rest_however_long_ago_it_last_worked(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    sid = done.session_id
    now = host.ledger._clock()
    session = await host.ledger.get_session(sid)
    await host.ledger.run(
        lambda conn: (
            conn.execute("UPDATE sessions SET last_active_at = ? WHERE id = ?", (now - 20 * 86400.0, sid)),
            conn.execute("UPDATE agents SET recalled_at = ? WHERE id = ?", (now - 4 * 86400.0, session.agent_id)),
        )
        and None
    )
    assert not await host.ledger.shelved(await host.ledger.get_session(sid))
    assert sid in {row["id"] for row in (await host.sessions_listing())["sessions"]}


async def test_a_commission_moved_to_another_session_is_new_there_whole_and_its_long_texts_still_open(hosts, tmp_path):
    content = "line of the list\n" * 500
    llm = ScriptedLLM([[call("write", {"file_path": "big.txt", "content": content}), finish("tool_calls")], _report("ready", "w")])
    host = _builtin(hosts, tmp_path, llm)
    done = await _over(host, await _dispatch(host, "write the list"))
    tool = next(entry for entry in (await host.journal.page(done.session_id, before=None, limit=50))["entries"] if entry["type"] == "tool")
    await wait_until(lambda: _kept(host, done, tool["args_full"]), what="the whole being written")
    other = (await host.open_session("Lan", "Other"))["session_id"]
    seen = (await host.sessions_listing())["cursor"]
    left_rev = next(row["rev"] for row in (await host.sessions_listing())["sessions"] if row["id"] == done.session_id)
    await host.ledger.update(done.id, session_id=other)
    changed = await host.journal.changes(other, since=seen, limit=100)
    assert {"turn", "brief", "tool", "report"} <= {entry["type"] for entry in changed["entries"]}
    ref = tool["args_full"]
    whole = await host.journal.content(other, ref["commission"], ref["seq"], "args", 0)
    assert whole is not None and whole["size"] == ref["size"]
    # It went with the commission: with the session it left nothing of it is, whose cleaning is none of its.
    was, now = await _journal_of(host, done.session_id), await _journal_of(host, other)
    assert not list(was.glob("*.txt")) and [item.name for item in now.iterdir()] == [f"{done.id}-{ref['seq']}-args.txt"]
    # The session it left is newer for it.
    left = await host.ledger.run(
        lambda conn: conn.execute(
            "SELECT MAX(rowid) FROM events WHERE commission_id = ?", (f"session:{done.session_id}",)
        ).fetchone()[0]
    )
    assert left > left_rev
    assert await host.space_keeper.clear_session(done.session_id)
    assert (await host.journal.content(other, ref["commission"], ref["seq"], "args", 0))["size"] == ref["size"]
    # Nor is it anywhere to be read once the session it is in was cleaned.
    assert await host.space_keeper.clear_session(other)
    assert await host.journal.content(other, ref["commission"], ref["seq"], "args", 0) is None
    assert not was.exists() and not now.exists()
    # Where it is not is not looked into: what lies with the session it left is not its any more.
    texts = host.task_agents.journal_texts
    texts.put(was.parent, done.id, ref["seq"], "args", "left behind")
    await texts.written_out()
    assert await host.journal.content(other, ref["commission"], ref["seq"], "args", 0) is None


async def _journal_of(host: Any, session_id: str) -> Path:
    return Path(host.task_agents.session_dir_of(await host.ledger.get_session(session_id))) / "journal"


async def test_a_long_text_on_its_way_to_another_session_is_not_removed_with_the_one_it_leaves(hosts, tmp_path, monkeypatch):
    import threading

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    other = (await host.open_session("Lan", "Other"))["session_id"]
    commission, _ = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", session_id=sid)
    await host.ledger.transition(commission.id, "working")
    await host.ledger.transition(commission.id, "failed", reason="test")
    seq = await host.ledger.append_event(commission.id, "tool_start", {"tool_name": "write"})
    texts = host.task_agents.journal_texts
    texts.put((await _journal_of(host, sid)).parent, commission.id, seq, "args", "a long text")
    await texts.written_out()
    held = threading.Event()
    look = host.ledger.get_session

    async def moved_meanwhile(session_id: str) -> Any:
        # As its cleaning begins to look: the writing thread is behind, and the commission goes on elsewhere.
        monkeypatch.setattr(host.ledger, "get_session", look)
        texts._pool().submit(held.wait)
        await host.ledger.update(commission.id, session_id=other)
        asyncio.get_running_loop().call_later(0.3, held.set)
        return await look(session_id)

    monkeypatch.setattr(host.ledger, "get_session", moved_meanwhile)
    try:
        assert await host.space_keeper.clear_session(sid)
    finally:
        held.set()
    assert (await host.journal.content(other, commission.id, seq, "args", 0))["text"] == "a long text"


async def test_what_passes_to_a_member_on_a_merge_is_new_there_read_and_pushed(hosts, tmp_path):
    from nekopower.host.journal import stream

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    stays = await host.ledger.create_session(name="Shop/worker", lanlan_name="Lan", kind="line", project="Shop")
    gone = await host.ledger.create_session(name="Shop/worker 2", lanlan_name="Lan", kind="line", project="Shop")
    waiting, _ = await host.ledger.create(
        lanlan_name="Lan", title="fix the header", dispatch_text="fix the header", source="dispatch",
        route="task_agent", project="Shop", session_id=gone.id, status="queued",
    )
    # Something said to it while it waits: it is in the journal of the member it waits in.
    await host.ledger.append_event(waiting.id, "told", {"text": "the blue one, please"})
    seq = await host.ledger.append_event(waiting.id, "tool_start", {"tool_name": "write"})
    texts = host.task_agents.journal_texts
    texts.put((await _journal_of(host, gone.id)).parent, waiting.id, seq, "args", "a long text")
    assert {entry["commission"] for entry in (await host.journal.page(gone.id, before=None, limit=50))["entries"]} == {waiting.id}
    # A page of the one that stays has read all there was.
    seen = await host.ledger.run(lambda conn: conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])
    hub = await host.journal_hub()
    listener = await hub.connect([stays.id], seen)

    _now, _was, passed = await host.ledger.merge_agents(gone.id, stays.id)

    assert passed == (waiting.id,)
    # What is kept whole of it is with the one that stays, and there alone.
    assert (await host.journal.content(stays.id, waiting.id, seq, "args", 0))["text"] == "a long text"
    assert not list((await _journal_of(host, gone.id)).iterdir())
    changed = await host.journal.changes(stays.id, since=seen, limit=100)
    assert {entry["commission"] for entry in changed["entries"]} == {waiting.id}
    await asyncio.sleep(stream.GATHER_SECONDS * 3)
    told = []
    while not listener.queue.empty():
        told.append(listener.queue.get_nowait())
    assert any(note.event == "item" and note.data["entry"]["commission"] == waiting.id for note in told)
    # The one merged is in no list any more: a page is told to drop it.
    assert any(gone.id in note.data.get("gone", ()) for note in told if note.event == "sessions")


async def test_what_the_user_writes_to_a_session_is_given_to_it_once_and_whole_and_nothing_of_the_main_dialogue(hosts, tmp_path, monkeypatch):
    from nekopower.host.conversation import ROLE_USER, RecentConversation
    from utils.tokenize import count_tokens

    llm = ScriptedLLM([[say("On it."), *_report("ready", "sorted")]])
    host = _builtin(hosts, tmp_path, llm)
    # A main dialogue of its own: what the process keeps is every host's that is not given one.
    own = RecentConversation()
    monkeypatch.setattr(host, "conversation", own)
    monkeypatch.setattr(host.task_agents, "_conversation", own)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    # Said to her before, in the main dialogue: not to the session.
    own.note("Lan", ROLE_USER, "PRIVATE-CHAT I had a fight with my mother")
    rules = "\n".join(f"rule {n}: leave shelf {n} as it is" for n in range(1, 120)) + "\nlast: do not touch the footer"
    assert count_tokens(rules) > 600 * 2
    await wait_status(host, await host.commission_in_session(sid, rules), "done")
    sent = json.dumps(llm.requests[0], ensure_ascii=False)
    assert sent.count("last: do not touch the footer") == 1 and sent.count("rule 1: leave shelf 1") == 1
    assert "PRIVATE-CHAT" not in sent


def test_the_agency_warns_before_what_is_too_long_is_sent_by_the_measure_it_is_refused_by():
    import re

    from config.nekopower_settings import AGENCY_COMMISSION_TEXT_MAX_TOKENS
    from utils.tokenize import count_tokens

    agency = FIXTURES.parent
    most = re.search(r"export const MOST = (\d+)", (agency / "lengths.ts").read_text(encoding="utf-8"))
    assert most is not None and int(most[1]) == AGENCY_COMMISSION_TEXT_MAX_TOKENS
    # The page has no tokenizer: what it makes out is held to these counts by its own test.
    pairs = re.findall(r"^      \['([^']+)', (\d+)\],$", (agency / "agency.test.ts").read_text(encoding="utf-8"), re.MULTILINE)
    assert len(pairs) == 5
    assert [(text, count_tokens(text)) for text, _told in pairs] == [(text, int(told)) for text, told in pairs]


async def test_what_the_user_writes_to_a_session_is_shown_whole_and_what_is_too_long_for_that_is_refused(hosts, tmp_path, monkeypatch):
    from config import nekopower_settings

    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("On it."), *_report("ready", "sorted")]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    rules = "\n".join(f"rule {n}: leave shelf {n} as it is" for n in range(1, 120)) + "\nlast: do not touch the footer"
    filed = await host.commission_in_session(sid, rules)
    await wait_status(host, filed, "done")
    brief = next(entry for entry in (await host.journal.page(sid, before=None, limit=50))["entries"] if entry["type"] == "brief")
    assert brief["text"] == rules
    monkeypatch.setattr(nekopower_settings, "AGENCY_COMMISSION_TEXT_MAX_TOKENS", 100)
    with pytest.raises(ValueError, match="too_long"):
        await host.commission_in_session(sid, rules)
    # Nothing filed for it.
    assert [item.id for item in await host.ledger.select(session_id=sid)] == [filed]


async def test_an_answer_to_a_question_whose_session_closed_meanwhile_is_shown_as_the_user_gave_it(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    taken: list[str] = []

    async def taken_up(commission_id: str, **kwargs: Any) -> bool:
        [text] = untold(host, commission_id)
        taken.append(text)
        return True

    monkeypatch.setattr(host.task_agents, "_take_up_again", taken_up)
    questions = [{"id": "a", "question": "Which colour?", "options": [{"label": "Blue", "value": "b1"}, {"label": "Red", "value": "r1"}]}]
    # Picked on a page (which hands back the option's value, by where the question stands), or typed.
    for picked, typed, shown in (({"0": ["b1"]}, "", "Blue"), (None, "  blue please\n  and quick", "  blue please\n  and quick")):
        commission, _created = await host.ledger.create(
            lanlan_name="Lan", title="paint", dispatch_text="paint", source="console", session_id=sid, lang="en"
        )
        await host.ledger.update(commission.id, route="task_agent")
        await host.ledger.transition(commission.id, "working")
        ask = {"kind": "questions", "id": "q1", "questions": questions}
        await host.ledger.transition(commission.id, "waiting_user", reason="test", pending_question=json.dumps(ask))
        assert await host.task_agents._answer_closed(
            commission.id, typed, question_id="q1", selected=picked, replied_in_chat=picked is None
        )
        # Its runtime is given what it reads answers as, as before.
        (row,) = [event.payload for event in await host.ledger.events(commission.id) if event.type == "answered"]
        assert row["text"] == taken[-1] and row["text"] != shown and ("Blue" in taken[-1] or picked is None)
        entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
        (asked,) = [entry for entry in entries if entry["type"] == "ask" and entry["commission"] == commission.id]
        assert asked["answer"] == shown
        await host.ledger.transition(commission.id, "done", reason="test")


async def test_a_thought_cut_short_by_a_request_tried_again_is_not_run_on_into_the_next(hosts, tmp_path, monkeypatch):
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "TASK_AGENT_STREAM_BACKOFF_BASE_SECONDS", 0.0)
    llm = ScriptedLLM(
        [
            [think("FIRST attempt half"), ConnectionResetError("reset")],
            [think("SECOND attempt whole."), *_report("ready", "sorted")],
        ]
    )
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    await wait_status(host, await host.commission_in_session(sid, "sort the list"), "done")
    entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
    assert [entry["text"] for entry in entries if entry["type"] == "thinking"] == ["FIRST attempt half", "SECOND attempt whole."]


async def test_a_redirect_its_runtime_refuses_is_in_the_journal_once_it_is_said_to_it_after_all(hosts, tmp_path):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("Sorting."), held, *_report("ready", "sorted")], _report("ready", "sorted otherwise")]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    cid = await host.commission_in_session(sid, "sort the list")
    await wait_status(host, cid, "working")
    core = host.task_agents._builtin_runtime.core
    await wait_until(lambda: any(core.opened(each).running for each in core.session_ids), what="its run being at work")
    (session,) = [core.opened(each) for each in core.session_ids]

    async def refused() -> bool:
        return any(event.type == "error" for event in await host.ledger.events(cid))

    # Its conversation is being summed up: nothing can be redirected now.
    session._compacting = True
    try:
        assert await host.redirect(cid, "do it otherwise")
        await wait_until(refused, what="the redirect being refused")
    finally:
        session._compacting = False
    # The refusal names the one it is of.
    of = {event.type: event.payload.get("serial") for event in await host.ledger.events(cid) if event.type in ("redirected", "error")}
    assert isinstance(of["redirected"], int) and of["redirected"] == of["error"]
    gate.set()
    await _over(host, cid)
    # Said before the commission is done, as more of its work: a turn of its own, begun with that.
    entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
    assert [entry["end"] for entry in entries if entry["type"] == "turn"] == ["done", "done"]
    assert [entry["text"] for entry in entries if entry["type"] == "brief"] == ["sort the list", "do it otherwise"]
    assert [entry["code"] for entry in entries if entry["type"] == "notice"] == ["runtime_error"]


async def test_what_was_said_while_work_waited_for_a_place_comes_after_the_work_itself(hosts, tmp_path, monkeypatch):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, *_report("ready", "one is done")], _report("ready", "sorted")]))
    busy = (await host.open_session("Lan", "Kitchen"))["session_id"]
    mine = (await host.open_session("Lan", "Moving"))["session_id"]
    await wait_status(host, await host.commission_in_session(busy, "one"), "working")
    # One place, and it is taken: what is said to the other session waits for it.
    monkeypatch.setattr(host.task_agents, "_max_concurrent", 1)
    waiting = await host.commission_in_session(mine, "sort the list")
    assert (await host.ledger.get(waiting)).status == "queued"
    for more in ("extra 1", "extra 2"):
        assert await host.tell(waiting, more)
    gate.set()
    await _over(host, waiting)
    entries = (await host.journal.page(mine, before=None, limit=50))["entries"]
    assert [entry["text"] for entry in entries if entry["type"] == "brief"] == ["sort the list", "extra 1", "extra 2"]
    (outline,) = (await host.journal.outline(mine))["turns"]
    assert outline["brief"] == "sort the list"


async def test_a_side_question_asked_while_it_waits_for_the_user_is_no_turn_of_its_work(hosts, tmp_path):
    llm = ScriptedLLM([_report("waiting", "Which list?"), [say("Waiting on you."), finish("stop")]])
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    cid = await host.commission_in_session(sid, "sort the list")
    await wait_status(host, cid, "waiting_user")

    async def turns() -> list[Any]:
        entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
        return [(entry["end"], entry["id"]) for entry in entries if entry["type"] == "turn"]

    # Its run is over: it waits for the user with no run at work.
    for _ in range(200):
        before = await turns()
        if before and before[-1][0] == "done":
            break
        await asyncio.sleep(0.02)
    assert [end for end, _id in before] == ["done"]
    answered = await host.task_agents.ask_ephemeral(cid, "what are you doing?")
    assert "Waiting on you." in json.dumps(answered)
    await host.task_agents.settle()
    # What it used is counted; no run of its work began.
    assert any(event.payload.get("ephemeral") for event in await host.ledger.events(cid) if event.type == "usage")
    assert await turns() == before


async def test_pieces_of_text_said_while_written_rows_wait_to_be_worked_out_wait_behind_one_of_those_at_most(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    hub = await host.journal_hub()
    await hub.connect([], None)
    piece = {"session": "s", "entry": "x", "type": "reply", "turn": "t", "commission": "c", "offset": 0, "text": "a"}
    # Told one after the other, with nothing worked out between.
    for _ in range(3):
        hub._rows_written()
        hub.delta(piece)
    assert [kind for kind, _data in hub._work] == ["rows", "delta", "delta", "delta"]


async def test_where_a_session_is_kept_is_asked_again_after_it_could_not_be_told_once(hosts, tmp_path, monkeypatch):
    from types import SimpleNamespace

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    get_session = host.ledger.get_session
    failures = [OSError("the ledger is busy")]

    async def once_failing(session_id: str) -> Any:
        if failures:
            raise failures.pop()
        return await get_session(session_id)

    monkeypatch.setattr(host.ledger, "get_session", once_failing)
    held = SimpleNamespace(session_id=sid)
    assert await manager._journal_dir(held) is None
    assert await manager._journal_dir(held) == manager.session_dir_of(await get_session(sid))


async def test_what_is_written_while_a_journal_is_read_is_in_that_answer_or_the_next_and_never_lost(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    kept, read_anew = [
        (await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="console", session_id=sid))[0]
        for title in ("kept", "read anew")
    ]
    for item in (kept, read_anew):
        await host.ledger.append_event(item.id, "told", {"text": f"{item.title}: first"})
    seen = max(entry["rev"] for entry in (await host.journal.changes(sid, since=0, limit=100))["entries"])
    # One of them has something new: it is read anew, the other is as it was kept.
    await host.ledger.append_event(read_anew.id, "told", {"text": "read anew: second"})
    ensure = host.journal._ensure

    async def written_meanwhile(marks: Any, *args: Any) -> Any:
        # Between what is on record being looked at and what is new being read: one row to each.
        await host.ledger.append_event(kept.id, "told", {"text": "kept: meanwhile"})
        await host.ledger.append_event(read_anew.id, "told", {"text": "read anew: meanwhile"})
        monkeypatch.setattr(host.journal, "_ensure", ensure)
        return await ensure(marks, *args)

    monkeypatch.setattr(host.journal, "_ensure", written_meanwhile)
    told: list[str] = []
    for _ in range(3):
        answer = (await host.journal.changes(sid, since=seen, limit=100))["entries"]
        told.extend(entry["text"] for entry in answer if entry["type"] == "brief")
        seen = max([seen, *(entry["rev"] for entry in answer)])
    assert {"read anew: second", "kept: meanwhile", "read anew: meanwhile"} <= set(told)


async def test_a_row_written_as_the_hub_starts_is_told_to_one_that_read_up_to_before_it(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import listing, stream

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", session_id=sid)
    run = host.ledger.run
    written: list[int] = []
    once: list[bool] = []

    async def then_a_row(work: Any) -> Any:
        found = await run(work)
        if not once:
            once.append(True)
            # Right after where the ledger ends was read, as it starts.
            await host.ledger.append_event(commission.id, "told", {"text": "said as it started"})
            written.append(await run(lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])))
        return found

    hub = stream.Hub(host.ledger, host.journal, lambda ids: listing.rows(host, ids), host._question_of)
    monkeypatch.setattr(host.ledger, "run", then_a_row)
    await hub.start()
    monkeypatch.setattr(host.ledger, "run", run)
    try:
        # A page that read up to before that row.
        listener = await hub.connect([sid], written[0] - 1)
        await asyncio.sleep(stream.GATHER_SECONDS * 3)
        told = []
        while not listener.queue.empty():
            told.append(listener.queue.get_nowait())
        assert any(note.event == "gap" for note in told) or any(
            note.event == "item" and note.data["entry"]["commission"] == commission.id for note in told
        )
    finally:
        await hub.close()


async def test_how_a_commission_stands_in_a_journal_read_is_as_of_the_rows_read_with_it(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", session_id=sid)
    await host.ledger.update(commission.id, route="task_agent")
    await host.ledger.transition(commission.id, "working")
    for question in ("q1", "q2"):
        ask = {"kind": "report", "id": question, "question": f"{question}?"}
        await host.ledger.transition(commission.id, "waiting_user", reason="test", pending_question=json.dumps(ask))
        if question == "q1":
            await host.ledger.transition(commission.id, "working", reason="the user answered")
            await host.ledger.append_event(commission.id, "answered", {"text": "yes"})
    ensure = host.journal._ensure

    async def answered_meanwhile(marks: Any, *args: Any) -> Any:
        # After what is on record was looked at, before its rows are read: the second is answered.
        await host.ledger.transition(commission.id, "working", reason="the user answered")
        await host.ledger.append_event(commission.id, "answered", {"text": "no"})
        monkeypatch.setattr(host.journal, "_ensure", ensure)
        return await ensure(marks, *args)

    monkeypatch.setattr(host.journal, "_ensure", answered_meanwhile)
    asks = [entry for entry in (await host.journal.changes(sid, since=0, limit=100))["entries"] if entry["type"] == "ask"]
    # Still asked, as of then: not taken back.
    assert [(entry["question_id"], entry["state"]) for entry in asks] == [("q1", "answered"), ("q2", "open")]


async def test_a_task_agent_a_commission_started_stands_in_its_journal_as_of_the_rows_read_with_it(hosts, tmp_path):
    from nekopower.host.journal.reader import _children

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    parent, _created = await host.ledger.create(lanlan_name="Lan", title="p", dispatch_text="p", source="console", session_id=sid)
    child, _created = await host.ledger.create(lanlan_name="Lan", title="c", dispatch_text="c", source="task_agent", parent_id=parent.id)
    last = lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0])  # noqa: E731
    before = await host.ledger.run(last)
    await host.ledger.transition(child.id, "working")
    working = await host.ledger.run(last)
    await host.ledger.transition(child.id, "done", reason="test")
    read = lambda upto: host.ledger.run(lambda conn: _children(conn, [parent.id], upto)[child.id])  # noqa: E731
    assert ((await read(before)).status, (await read(working)).status, (await read(working)).rev) == ("queued", "working", working)
    assert (await read(await host.ledger.run(last))).status == "done"


async def test_a_task_agent_that_was_taken_up_again_and_that_taken_back_is_told_anew_to_whoever_started_it(hosts, tmp_path):
    """It stands as it did, and as newer than what a page was told in between: of two, a page keeps the newer."""
    from nekopower.host.journal import listing
    from nekopower.host.journal.reader import _children
    from nekopower.host.journal.stream import _rows_after

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    ledger, sid = host.ledger, (await host.open_session("Lan", "Moving"))["session_id"]
    parent, _created = await ledger.create(lanlan_name="Lan", title="p", dispatch_text="p", source="console", session_id=sid)
    child, _created = await ledger.create(lanlan_name="Lan", title="c", dispatch_text="c", source="task_agent", parent_id=parent.id)
    await ledger.transition(child.id, "working")
    await ledger.transition(child.id, "failed", reason="test")
    said = await ledger.to_tell_add(child.id, "said", "try again", noted=("told", {"text": "try again"}))
    await ledger.transition(child.id, "queued", taken_up_for=said.event_seq)

    async def stands() -> tuple[str, int]:
        def read(conn: Any) -> Any:
            return _children(conn, [parent.id], int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]))[child.id]

        shown = await ledger.run(read)
        return shown.status, shown.rev

    async def listed() -> tuple[int, int]:
        row = (await listing.rows(host, [sid]))[sid]
        return row["rev"], row["subagents_running"]

    (was, seen), (row, at_work) = await stands(), await listed()
    assert at_work == 1
    assert was == "queued" and (await ledger.take_back_going_on(child.id, said.event_seq))[1].status == "failed"
    now, rev = await stands()
    assert now == "failed" and rev > seen
    # So does the row of the session that started it: none is at work any more.
    newer, at_work = await listed()
    assert at_work == 0 and newer > row
    # And the page that shows who started it is told of that.
    assert any(sid in row["sessions"] for row in await ledger.run(lambda conn: _rows_after(conn, seen)))


async def test_what_the_user_picked_for_a_question_its_session_still_holds_is_on_record_as_the_options_read(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", session_id=sid)
    question = {"kind": "questions", "questions": [{"id": "a", "question": "Which?", "options": [{"label": "Blue", "value": "b1"}, {"label": "Red", "value": "r1"}]}]}
    await host.task_agents._note_tool_answer(commission.id, question, {"text": "", "selected": {"0": ["b1"]}})
    await host.task_agents._note_tool_answer(commission.id, question, {"text": "  as it is\n  here"})
    rows = await host.ledger.run(
        lambda conn: [json.loads(row[0])["text"] for row in conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'tool_answered' ORDER BY rowid", (commission.id,)
        )]
    )
    assert rows == ["Blue", "  as it is\n  here"]


async def test_what_the_user_picked_for_a_copys_question_is_shown_as_the_options_read_and_goes_back_as_before(hosts, tmp_path, monkeypatch):
    from types import SimpleNamespace

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    copy, _created = await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="console", session_id=sid)
    manager = host.task_agents
    questions = [{"id": "a", "question": "Which?", "options": [{"label": "Blue", "value": "b1"}, {"label": "Red", "value": "r1"}]}]

    async def answered(commission_id: str, question: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        # What the host writes as it asks and is answered (``_ask``): the question, and its answer.
        answer = {"text": "", "selected": {"0": ["b1"]}}
        await host.ledger.append_event(commission_id, "asked", {"question_id": "q1", "kind": "questions", "summary": "Which?"})
        await host.ledger.append_event(commission_id, "status", {"from": "working", "to": "waiting_user"})
        await manager._note_tool_answer(commission_id, question, answer)
        await host.ledger.append_event(commission_id, "status", {"from": "waiting_user", "to": "working"})
        return answer

    monkeypatch.setattr(manager, "_at_work_in", lambda session_id: session_id)
    monkeypatch.setattr(manager, "_ask", answered)
    # A copy, which hands what the user answered back with its commission.
    manager._sessions[copy.id] = SimpleNamespace(carries_on_for="the commission it is a copy for", session_id=copy.id, handed=[])
    try:
        await manager._cb_ask_user(copy.id, {"questions": questions})
    finally:
        # Not one the host has to close as it shuts down.
        manager._sessions.pop(copy.id, None)
    (row,) = [event.payload for event in await host.ledger.events(copy.id) if event.type == "answered"]
    # What goes back is as it was; what the journal shows is the option as it reads.
    assert (row["text"], row["said"]) == ("b1", "Blue")
    entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
    # Answered once, on its question: nothing the user said besides.
    assert [entry["answer"] for entry in entries if entry["type"] == "ask"] == ["Blue"]
    assert not {"Blue", "b1"} & {entry["text"] for entry in entries if entry["type"] == "brief"}


async def test_the_agency_hands_no_work_to_a_messengers_conversation(hosts, tmp_path):
    from nekopower.host.ledger import SESSION_KIND_DIALOGUE

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    messenger = await host.ledger.create_session(name="Messenger", lanlan_name="Lan", kind=SESSION_KIND_DIALOGUE)
    with pytest.raises(ValueError, match="not_taking_work"):
        await host.commission_in_session(messenger.id, "sort the list")
    assert await host.ledger.select(session_id=messenger.id) == []


async def test_a_hub_started_as_the_host_shuts_down_is_closed_and_none_is_started_after(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import stream
    from nekopower.host.service import HostShuttingDown

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    starting, go_on = asyncio.Event(), asyncio.Event()
    start = stream.Hub.start
    started: list[Any] = []

    async def slow(self: Any) -> None:
        started.append(self)
        starting.set()
        await go_on.wait()
        await start(self)

    monkeypatch.setattr(stream.Hub, "start", slow)
    opening = asyncio.ensure_future(host.journal_hub())
    await starting.wait()
    # Shut down while it is being started: closed once it is, not left behind.
    closing = asyncio.ensure_future(host._close_journal_hub())
    await asyncio.sleep(0.05)
    go_on.set()
    await opening
    await closing
    (hub,) = started
    assert host._journal_hub is None and hub._task is None and hub._unsubscribe is None
    host._shut_down = True
    with pytest.raises(HostShuttingDown):
        await host.journal_hub()


async def test_the_list_of_those_put_away_goes_on_past_a_page_of_messengers(hosts, tmp_path, monkeypatch):
    from config import nekopower_settings
    from nekopower.host.ledger import SESSION_KIND_DIALOGUE

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    kept = []
    for name in ("Shop", "Garden", "Kitchen"):
        sid = (await host.open_session("Lan", name))["session_id"]
        await host.ledger.dismiss_agent(sid)
        kept.append(sid)
    messenger = await host.ledger.create_session(name="Messenger", lanlan_name="Lan", kind=SESSION_KIND_DIALOGUE, status="closed")
    await host.ledger.dismiss_agent(messenger.id)
    monkeypatch.setattr(nekopower_settings, "LIBRARY_PAGE_MAX_ROWS", 1)
    seen, before, pages = [], None, 0
    while True:
        page = await host.sessions_listing(archived=True, before=before)
        seen.extend(row["id"] for row in page["sessions"])
        pages += 1
        if page["next"] is None:
            break
        assert before is None or page["next"] < before
        before = page["next"]
    assert sorted(seen) == sorted(kept) and messenger.id not in seen and pages == 4


async def test_a_session_left_for_a_new_one_on_recall_is_gone_for_a_page_that_shows_it(hosts, tmp_path):
    from nekopower.host.journal import stream

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Shop"))["session_id"]
    await host.ledger.dismiss_agent(sid)
    hub = await host.journal_hub()
    listener = await hub.connect([], None)
    made, _agent, changed = await host.ledger.recall_agent(sid, into={"kind": "line", "project": "Blog", "workdir": None, "seat": ""})
    assert changed and made.id != sid
    await asyncio.sleep(stream.GATHER_SECONDS * 3)
    told = []
    while not listener.queue.empty():
        told.append(listener.queue.get_nowait())
    assert any(note.event == "sessions" and sid in (note.data.get("gone") or ()) for note in told)
    assert sid not in [row["id"] for row in (await host.sessions_listing(archived=True))["sessions"]]


async def test_work_handed_to_a_session_by_a_page_that_closes_meanwhile_is_handed_over_all_the_same(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("On it."), *_report("ready", "sorted")]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    submit = manager.submit
    reached = asyncio.Event()

    async def slow(*args: Any, **kwargs: Any) -> bool:
        reached.set()
        await asyncio.sleep(0.2)
        return await submit(*args, **kwargs)

    monkeypatch.setattr(manager, "submit", slow)
    asking = asyncio.ensure_future(host.commission_in_session(sid, "sort the list by weight"))
    await reached.wait()
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    [filed] = await host.ledger.select(session_id=sid)
    assert (await wait_status(host, filed.id, "done", "failed")).status == "done"


async def test_work_queued_and_then_not_handed_over_is_out_of_the_queue_before_it_is_failed(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    # No place free: it is queued.
    monkeypatch.setattr(manager, "_max_concurrent", 0)

    def broken(_commission: Any) -> bool:
        raise RuntimeError("could not look")

    monkeypatch.setattr(manager, "_try_carry_on", broken)
    with pytest.raises(RuntimeError):
        await host.commission_in_session(sid, "sort the list by weight")
    [filed] = await host.ledger.select(session_id=sid)
    assert filed.status == "failed" and filed.id not in manager._queue


async def test_a_sentence_said_seeing_a_question_answers_that_one_where_its_session_was_closed_meanwhile(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    commission, _created = await host.ledger.create(
        lanlan_name="Lan", title="tidy", dispatch_text="tidy", source="console", session_id=sid, lang="en"
    )
    await host.ledger.update(commission.id, route="task_agent")
    await host.ledger.transition(commission.id, "working")
    ask = {"kind": "question", "id": "q1", "question": "Go on?", "options": ["yes", "no"]}
    await host.ledger.transition(commission.id, "waiting_user", reason="test", pending_question=json.dumps(ask))
    given: list[dict[str, Any]] = []

    async def answer(commission_id: str, text: str, choice: Any = None, **kwargs: Any) -> bool:
        given.append({"text": text, **kwargs})
        return True

    monkeypatch.setattr(host.task_agents, "answer", answer)
    # No session of it is open (it waited, and its runtime went idle): what is said is the answer to q1 and no other.
    assert await host.task_agents.tell(commission.id, "go on", seen_question="q1")
    assert given and given[0]["question_id"] == "q1"


async def test_a_session_cleared_now_has_what_was_handed_to_be_written_into_its_journal_written_before(hosts, tmp_path):
    import threading

    from nekopower.host.journal import fulltext

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    session = await host.ledger.get_session(sid)
    directory = Path(host.task_agents.session_dir_of(session))
    texts = host.task_agents.journal_texts
    # The writing thread is behind (a slow disk): what is handed to it waits there.
    held = threading.Event()
    texts._pool().submit(held.wait)
    texts.put(directory, "c0ffee0000000009", 3, "result", "a long result")
    clearing = asyncio.ensure_future(host.space_keeper.clear_session(sid))
    # Cleared now, had it not waited for it; then the write would bring the directory back.
    await asyncio.sleep(0.3)
    held.set()
    assert await clearing
    await texts.written_out()
    # Written before it was cleared, and cleared with the rest: not brought back after.
    assert not (directory / fulltext.JOURNAL_DIR_NAME).exists()


async def test_a_long_thought_whose_row_could_not_be_written_is_not_kept_whole(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import fulltext

    host = _builtin(hosts, tmp_path, ScriptedLLM([[think("x" * 6000), say("done"), *_report("ready", "ok")]]))
    append = host.ledger.append_event

    async def failing(commission_id: str, kind: str, payload: Any = None) -> int:
        if kind == "thinking_end":
            raise RuntimeError("the disk said no")
        return await append(commission_id, kind, payload)

    monkeypatch.setattr(host.ledger, "append_event", failing)
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    texts = host.task_agents.journal_texts
    await texts.written_out()
    directory = Path(host.task_agents.session_dir_of(await host.ledger.get_session(done.session_id)))
    journal = directory / fulltext.JOURNAL_DIR_NAME
    assert not journal.exists() or not list(journal.glob("*-text.txt"))
    # What was taken for it is given back.
    assert texts._used.get(str(directory), 0) == 0


async def test_one_who_connects_after_another_does_not_move_where_that_one_is_told_from(hosts, tmp_path, monkeypatch):
    from nekopower.host.journal import stream

    host = _builtin(hosts, tmp_path, ScriptedLLM([_thinks_says_and_looks(), _report("ready", "tidied")]))
    hub = await host.journal_hub()
    seen = await hub.connect([], None)
    hub.disconnect(seen)
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    await asyncio.sleep(stream.GATHER_SECONDS * 3)
    run = host.ledger.run
    # Where the pages stand: they read all there was (nothing was worked out while nobody was connected).
    last = await run(lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]))
    first_read, first_on, second_on = asyncio.Event(), asyncio.Event(), asyncio.Event()
    looked: list[int] = []

    async def held_run(work: Any) -> Any:
        # Only where a page that connects reads where the rows stand.
        if "COALESCE(MAX(rowid), 0)" not in str(getattr(getattr(work, "__code__", None), "co_consts", ())):
            return await run(work)
        looked.append(1)
        if len(looked) == 1:
            found = await run(work)
            first_read.set()
            await first_on.wait()
            return found
        await second_on.wait()
        return await run(work)

    monkeypatch.setattr(host.ledger, "run", held_run)
    first = asyncio.ensure_future(hub.connect([done.session_id], last))
    await first_read.wait()
    # A second page connects while the first has read where the rows stand.
    second = asyncio.ensure_future(hub.connect([done.session_id], last))
    await asyncio.sleep(0.02)
    first_on.set()
    one = await first
    # A row is written once the first is among those told, and the second reads after it.
    await host.ledger.append_event(done.id, "notice", {"code": "lesson", "level": "info"})
    written = await run(lambda conn: int(conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0]))
    second_on.set()
    await second
    await asyncio.sleep(stream.GATHER_SECONDS * 3)
    told = []
    while not one.queue.empty():
        told.append(one.queue.get_nowait())
    # The row written while the second connected is told to the first, or the first is told it missed something.
    assert any(note.event == "gap" or (note.row is not None and note.row >= written) for note in told)


async def test_no_work_is_taken_in_the_agency_while_nekopower_is_switched_off(hosts, tmp_path):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    host._enabled_switch = lambda: False
    with pytest.raises(ValueError, match="switched_off"):
        await host.commission_in_session(sid, "sort the list by weight")
    host._enabled_switch = lambda: True
    host._task_agents_enabled = lambda: False
    with pytest.raises(ValueError, match="switched_off"):
        await host.commission_in_session(sid, "sort the list by weight")
    # Nothing was filed.
    assert await host.ledger.select(session_id=sid) == []



async def test_work_said_in_the_agency_and_switched_off_as_it_is_handed_over_is_refused_as_switched_off(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("begun"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    submit = manager.submit

    async def switched_off_meanwhile(*args: Any, **kwargs: Any) -> bool:
        # Filed, and being handed over: NekoPower is switched off now.
        host._enabled_switch = lambda: False
        return await submit(*args, **kwargs)

    monkeypatch.setattr(manager, "submit", switched_off_meanwhile)
    with pytest.raises(ValueError, match="switched_off"):
        await host.commission_in_session(sid, "sort the list by weight")
    [filed] = await host.ledger.select(session_id=sid)
    assert filed.status == "cancelled" and filed.started_at is None


async def test_work_said_in_the_agency_that_the_host_shuts_down_on_as_it_is_handed_over_is_refused(hosts, tmp_path, monkeypatch):
    from nekopower.host.task_agents.types import _SHUT_DOWN_REASON

    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("begun"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    read_limit = manager._read_limit

    async def shutting_down(*args: Any, **kwargs: Any) -> Any:
        # Filed, and being handed over: the host is shutting down now.
        manager._closed = True
        return await read_limit(*args, **kwargs)

    monkeypatch.setattr(manager, "_read_limit", shutting_down)
    try:
        with pytest.raises(ValueError, match="not_taking_work"):
            await host.commission_in_session(sid, "sort the list by weight")
    finally:
        # (Shut down for real as the test ends.)
        manager._closed = False
    [filed] = await host.ledger.select(session_id=sid)
    assert (filed.status, filed.started_at) == ("failed", None)
    assert any(event.payload.get("reason") == _SHUT_DOWN_REASON for event in await host.ledger.events(filed.id) if event.type == "status")


# Its work was sent and the start failed after that as the host shuts down, or the start failed by itself.
@pytest.mark.parametrize("sent", [True, False])
async def test_work_said_in_the_agency_that_was_begun_and_failed_was_taken(hosts, tmp_path, monkeypatch, sent):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents

    async def begun_and_failed(commission: Any, *, on_launch_result: Any, **_kwargs: Any) -> bool:
        await host.ledger.transition(commission.id, "working", reason="taken up")
        await host.ledger.transition(commission.id, "failed", reason="its start failed")
        await on_launch_result(sent, False)
        manager._closed = sent
        return False

    monkeypatch.setattr(manager, "submit", begun_and_failed)
    try:
        # Its number is given: said to be refused, it would be said again, and done twice over.
        cid = await host.commission_in_session(sid, "sort the list by weight")
    finally:
        manager._closed = False
    [filed] = await host.ledger.select(session_id=sid)
    assert (filed.id, filed.status) == (cid, "failed") and filed.started_at is not None


# Of three pieces of a call's output: which found no room, which could not be put on record, which
# was put on record and stopped before it was handed over to be written; how much its entry says
# there is, and how much of it is read (None: nothing).
@pytest.mark.parametrize(
    ("no_room", "failing", "stopped", "said", "read"),
    [
        (None, None, None, 12000, 12000),
        (0, None, None, None, None), (1, None, None, None, None), (2, None, None, None, None),
        # What could not be put on record goes with the next. (Where it found no room, it is in no whole then either.)
        (None, 0, None, 12000, 12000), (None, 1, None, 12000, 12000), (0, 0, None, None, None), (1, 1, None, None, None),
        # The last of them is on no record yet: what is there is all that was put on it.
        (None, 2, None, 8000, 8000), (2, 2, None, 8000, 8000),
        # On record, and not there: never what is there as if it were all.
        (None, None, 0, 12000, None), (None, None, 1, 12000, None), (None, None, 2, 12000, None),
    ],
)
async def test_output_is_read_whole_where_its_entry_says_so_and_not_where_it_misses_a_piece(
    hosts, tmp_path, monkeypatch, no_room, failing, stopped, said, read
):
    from types import SimpleNamespace

    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    cid = (await host.ledger.create(lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", session_id=sid))[0].id
    manager = host.task_agents
    await host.ledger.append_event(cid, "turn_start", {})
    seq = await host.ledger.append_event(cid, "tool_start", {"tool_call_id": "a", "tool_name": "bash", "args": {"command": "ls"}})
    session = SimpleNamespace(
        commission_id=cid, session_id=sid, text=[], text_size=0, updates={}, update_names={}, reply_id=None,
        output_sizes={}, output_pending={}, call_seqs={"a": seq}, unwritten=[],
    )
    append_events, may_keep = host.ledger.append_events, manager._may_keep
    at = {"piece": 0}

    async def appending(*args: Any) -> Any:
        if at["piece"] == failing:
            raise OSError("the ledger is busy")
        written = await append_events(*args)
        if at["piece"] == stopped:
            raise asyncio.CancelledError
        return written

    async def keeping(*args: Any) -> bool:
        return at["piece"] != no_room and await may_keep(*args)

    monkeypatch.setattr(host.ledger, "append_events", appending)
    monkeypatch.setattr(manager, "_may_keep", keeping)
    for at["piece"] in range(3):
        session.updates.setdefault("a", []).append(str(at["piece"]) * 4000)
        try:
            assert await manager._flush(session) is (at["piece"] != failing)
        except asyncio.CancelledError:
            assert at["piece"] == stopped

    async def as_it_stands() -> tuple[int | None, int | None]:
        entries = (await host.journal.page(sid, before=None, limit=50))["entries"]
        ref = next(entry for entry in entries if entry["type"] == "tool")["result_full"]
        found = await host.journal.content(sid, cid, seq, "output", 0)
        return ref and ref["size"], found and found["size"]

    assert await as_it_stands() == (said, read)
    # Also once its turn is over with no end of the call.
    await host.ledger.append_event(cid, "ended", {"reason": "aborted"})
    assert await as_it_stands() == (said, read)
    if read is not None:
        # More is added between the look at its entry and the reading of it: not what was looked at.
        texts, reading = manager.journal_texts, manager.journal_texts.read

        async def added_to_first(directory: Any, *args: Any) -> Any:
            texts.put(directory, cid, seq, "output", "later", append=True, opens=False)
            return await reading(directory, *args)

        monkeypatch.setattr(texts, "read", added_to_first)
        assert await as_it_stands() == (said, None)


@pytest.mark.parametrize("busy", ["as-it-says-much", "as-a-call-begins", "as-its-run-ends", "for-a-while-then"])
async def test_what_it_said_is_in_the_journal_though_the_ledger_was_busy_as_it_was_to_be_written(hosts, tmp_path, monkeypatch, busy):
    """It goes with the next write, whole and once, in the reply it is of; and ahead of how the commission ended."""
    much = ["one " * 600, "two " * 600, "three " * 600]
    monkeypatch.setattr("config.nekopower_settings.REST_LOOK_RETRY_DELAYS", (0.01, 0.01))
    host = _builtin(hosts, tmp_path, ScriptedLLM([
        [*map(say, much), call("glob", {"pattern": "*.md"}), finish("tool_calls")], [say("That is "), say("all."), finish()],
    ]))
    writes, asked = host.ledger.append_events, []
    # Which write of what it said fails: that of a piece alone, of the rest before a call, of its last words.
    fails = {"as-it-says-much": {1}, "as-a-call-begins": {2}, "as-its-run-ends": {3}, "for-a-while-then": {3, 4, 5}}[busy]

    async def writing(commission_id: str, rows: Any) -> Any:
        if any(kind == "text" for kind, _row in rows):
            asked.append(1)
            if len(asked) in fails:
                raise OSError("the ledger is busy")
        return await writes(commission_id, rows)

    monkeypatch.setattr(host.ledger, "append_events", writing)
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    assert len(asked) > max(fails)
    entries = (await host.journal.page(done.session_id, before=None, limit=80))["entries"]
    said = [entry["text"] for entry in entries if entry["type"] == "reply"]
    assert "".join(said) == "".join([*much, "That is all."])
    rows = [(event.type, event.payload.get("to")) for event in await host.ledger.events(done.id)]
    assert max(at for at, (kind, _to) in enumerate(rows) if kind == "text") < rows.index(("status", "done"))


async def test_what_can_never_be_written_does_not_keep_what_comes_after_it_out_of_the_journal(hosts, tmp_path):
    """Half a character, say: the ledger takes no such text, however often it is asked."""
    host = _builtin(hosts, tmp_path, ScriptedLLM([
        [say("half \ud83d"), call("glob", {"pattern": "*.md"}), finish("tool_calls")], [say("That is all."), finish()],
    ]))
    done = await _over(host, await _dispatch(host, "tidy the notes"))
    entries = (await host.journal.page(done.session_id, before=None, limit=80))["entries"]
    # Where it was, the page says that something is missing.
    shown = [entry.get("code") or entry.get("text") or entry["type"] for entry in entries if entry["type"] in ("reply", "tool", "notice")]
    assert done.status == "done" and [each for each in shown if each] == ["reply", "not_on_record", "tool", "That is all."]


async def test_work_said_in_the_agency_that_waits_for_a_place_is_not_begun_once_nekopower_is_switched_off(hosts, tmp_path, monkeypatch):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, say("done"), finish()], [say("begun"), finish()]]))
    busy = (await host.open_session("Lan", "Kitchen"))["session_id"]
    mine = (await host.open_session("Lan", "Moving"))["session_id"]
    first = await host.commission_in_session(busy, "one")
    await wait_status(host, first, "working")
    # One place, and it is taken: what is said to the other session waits for it.
    monkeypatch.setattr(host.task_agents, "_max_concurrent", 1)
    waiting = await host.commission_in_session(mine, "sort the list by weight")
    assert (await host.ledger.get(waiting)).status == "queued"
    host._enabled_switch = lambda: False
    gate.set()
    ended = await wait_status(host, waiting, "cancelled", "done", "failed")
    assert ended.status == "cancelled" and ended.started_at is None



async def test_work_said_in_the_agency_is_put_down_as_stopped_where_nekopower_is_switched_off_as_it_is_set_up(hosts, tmp_path, monkeypatch):
    gate = asyncio.Event()

    async def held() -> None:
        await gate.wait()

    host = _builtin(hosts, tmp_path, ScriptedLLM([[held, say("done"), finish()], [say("begun"), finish()]]))
    busy = (await host.open_session("Lan", "Kitchen"))["session_id"]
    mine = (await host.open_session("Lan", "Moving"))["session_id"]
    first = await host.commission_in_session(busy, "one")
    await wait_status(host, first, "working")
    monkeypatch.setattr(host.task_agents, "_max_concurrent", 1)
    waiting = await host.commission_in_session(mine, "sort the list by weight")
    assert (await host.ledger.get(waiting)).status == "queued"
    gateway = host.task_agents._gateway
    start = gateway.start

    async def switched_off_meanwhile() -> Any:
        # It has its place, and its run is being set up: NekoPower is switched off now.
        host._enabled_switch = lambda: False
        return await start()

    monkeypatch.setattr(gateway, "start", switched_off_meanwhile)
    gate.set()
    ended = await wait_status(host, waiting, "cancelled", "done", "failed", timeout=5.0)
    assert ended.status == "cancelled" and ended.started_at is None
    # Its session is not busy for good: it takes work again once NekoPower is on.
    host._enabled_switch = lambda: True
    monkeypatch.setattr(gateway, "start", start)
    await wait_until(lambda: not host.task_agents.running, what="the place being given back")
    again = await host.commission_in_session(mine, "again")
    begun = await wait_status(host, again, "working", "done", timeout=5.0)
    assert begun.started_at is not None



# Down as working by then, and its work not yet sent; or its start fails just then.
@pytest.mark.parametrize("failing", [False, True])
@pytest.mark.parametrize("shutting_down", [False, True])
async def test_work_said_in_the_agency_and_called_off_before_its_work_is_sent_is_refused(
    hosts, tmp_path, monkeypatch, shutting_down, failing
):
    llm = ScriptedLLM([[say("begun"), finish()]])
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    pay = manager._pay_first_request

    async def called_off_meanwhile(session: Any) -> bool:
        assert (await host.ledger.get(session.commission_id)).status == "working"
        if shutting_down:
            manager._closed = True
        else:
            host._enabled_switch = lambda: False
        if failing:
            raise RuntimeError("the disk said no")
        return await pay(session)

    monkeypatch.setattr(manager, "_pay_first_request", called_off_meanwhile)
    try:
        with pytest.raises(ValueError, match="not_taking_work" if shutting_down else "switched_off"):
            await host.commission_in_session(sid, "sort the list by weight")
    finally:
        # (Shut down for real as the test ends.)
        manager._closed = False
    # Nothing was done for it: said again, it is done once.
    assert llm.requests == []
    if not shutting_down:
        [filed] = await host.ledger.select(session_id=sid)
        assert filed.status == ("failed" if failing else "cancelled") and filed.started_at is not None


# As it is put on record as queued: switched off and stopped with everything, or the host shut down
# on it; the user stopped it; switched off, and nothing has stopped it yet; or taken up from the
# queue before it was switched off, so that its work may have been sent.
@pytest.mark.parametrize(
    ("off", "closed", "begun", "ends", "refused"),
    [
        (True, False, False, "cancelled", "switched_off"), (False, True, False, "failed", "not_taking_work"),
        (False, False, False, "cancelled", None), (True, False, False, None, None),
        (True, False, True, "cancelled", None),
    ],
)
async def test_work_said_in_the_agency_and_ended_as_it_is_queued_is_refused_where_it_was_called_off(
    hosts, tmp_path, monkeypatch, off, closed, begun, ends, refused
):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    # No place free: it is queued.
    monkeypatch.setattr(manager, "_max_concurrent", 0)
    append = host.ledger.append_event

    async def ended_meanwhile(commission_id: str, kind: str, payload: Any = None) -> int:
        seq = await append(commission_id, kind, payload)
        if kind == "queued":
            if begun:
                await host.ledger.transition(commission_id, "working", reason="taken up")
            if off:
                host._enabled_switch = lambda: False
            manager._closed = closed
            if ends is not None:
                await host.ledger.transition(commission_id, ends, reason="over")
        return seq

    monkeypatch.setattr(host.ledger, "append_event", ended_meanwhile)
    try:
        if refused is not None:
            with pytest.raises(ValueError, match=refused):
                await host.commission_in_session(sid, "sort the list by weight")
        else:
            assert await host.commission_in_session(sid, "sort the list by weight")
    finally:
        # (Shut down for real as the test ends.)
        manager._closed = False
    [filed] = await host.ledger.select(session_id=sid)
    assert (filed.status, filed.started_at is not None) == (ends or "queued", begun)


async def test_work_said_in_the_agency_that_is_queued_was_taken_also_where_the_ledger_cannot_be_read_then(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    # No place free: it is queued.
    monkeypatch.setattr(host.task_agents, "_max_concurrent", 0)
    append, get = host.ledger.append_event, host.ledger.get
    queued: list[str] = []

    async def noted(commission_id: str, kind: str, payload: Any = None) -> int:
        seq = await append(commission_id, kind, payload)
        if kind == "queued":
            queued.append(commission_id)
        return seq

    async def unreadable(commission_id: str) -> Any:
        if commission_id in queued:
            raise OSError("the disk said no")
        return await get(commission_id)

    monkeypatch.setattr(host.ledger, "append_event", noted)
    monkeypatch.setattr(host.ledger, "get", unreadable)
    # It has its place in the queue and is done from there: not told as failed.
    cid = await host.commission_in_session(sid, "sort the list by weight")
    monkeypatch.setattr(host.ledger, "get", get)
    assert queued == [cid] and (await get(cid)).status == "queued" and cid in host.task_agents._queue


async def test_work_said_in_the_agency_that_the_user_stops_as_it_is_set_up_was_taken(hosts, tmp_path, monkeypatch):
    llm = ScriptedLLM([[say("begun"), finish()]])
    host = _builtin(hosts, tmp_path, llm)
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    manager = host.task_agents
    pay = manager._pay_first_request

    async def stopped_meanwhile(session: Any) -> bool:
        await host.ledger.transition(session.commission_id, "cancelled", reason="the user stopped it")
        return await pay(session)

    monkeypatch.setattr(manager, "_pay_first_request", stopped_meanwhile)
    # Not refused: the user sees it in the session, stopped as they asked.
    cid = await host.commission_in_session(sid, "sort the list by weight")
    assert (await host.ledger.get(cid)).status == "cancelled" and llm.requests == []


async def test_work_said_in_the_agency_and_switched_off_as_it_is_started_is_refused_as_switched_off(hosts, tmp_path, monkeypatch):
    host = _builtin(hosts, tmp_path, ScriptedLLM([[say("begun"), finish()]]))
    sid = (await host.open_session("Lan", "Moving"))["session_id"]
    gateway = host.task_agents._gateway
    start = gateway.start

    async def switched_off_meanwhile() -> Any:
        # Filed and handed over, and being set up: NekoPower is switched off now.
        host._enabled_switch = lambda: False
        return await start()

    monkeypatch.setattr(gateway, "start", switched_off_meanwhile)
    with pytest.raises(ValueError, match="switched_off"):
        await host.commission_in_session(sid, "sort the list by weight")
    [filed] = await host.ledger.select(session_id=sid)
    assert filed.status == "cancelled" and filed.started_at is None


async def test_a_session_allowed_to_search_further_up_does_not_find_what_was_said_in_another(hosts, tmp_path):
    word = "marmalade"
    first = [[think(f"{word} " * 1000), say(f"The {word} is on the shelf."), finish()], _report("ready", "tidied")]
    host = _builtin(hosts, tmp_path, ScriptedLLM(first))
    done = await _over(host, await _dispatch(host, "tidy the kitchen"))
    kept = await _journal_of(host, done.session_id)
    await wait_until(lambda: asyncio.to_thread(lambda: kept.is_dir() and any(kept.iterdir())), what="the whole of the thought")
    (Path(done.workdir) / "note.txt").write_text(f"{word} here", encoding="utf-8")
    llm = ScriptedLLM([[call("grep", {"pattern": word, "path": str(host.paths.root())}), finish("tool_calls")], _report("ready", "looked")])
    again = _builtin(hosts, tmp_path, llm)

    async def asker(commission_id: str, ask: Any) -> str:
        return "once"

    again.permissions.set_asker(asker)
    await _over(again, await _dispatch(again, "find it"))
    (shown,) = [message["content"] for message in llm.requests[1] if message.get("role") == "tool"]
    # What the other worked on is found; what was said in it, and the whole of what it thought, is not. What it says
    # of itself (it searched for the word) is its own.
    assert "note.txt" in shown
    others = kept.parent.name
    assert f"{others}{chr(92)}transcript.jsonl" not in shown and f"{others}/transcript.jsonl" not in shown
    assert "is on the shelf" not in shown and "-text.txt" not in shown
    assert "transcript.jsonl" in shown
