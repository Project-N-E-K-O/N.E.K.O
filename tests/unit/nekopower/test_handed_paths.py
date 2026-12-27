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

"""What was handed over stays where it is when what is around it is cleaned, by hand or not."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from config.nekopower_settings import SPACE_UPKEEP_INTERVAL_SECONDS
from nekopower.host import handed_paths, storage
from nekopower.host.handed_files import collect_handed_files
from nekopower.host.handed_paths import HandedPaths, HandedRecord, HandedSeen, parts_of
from nekopower.host.paths import DEFAULT_PROJECT
from nekopower.host.storage import format_work_dir_id, remove_dir_safely, remove_handed
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

pytestmark = pytest.mark.unit

PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
SPILLED = b"s" * 5000
LONG_AGO = 40 * 86400.0


class World:
    """A host at a time of its own, and sessions in it whose commissions ended long ago."""

    def __init__(self, host: Any) -> None:
        self.host, self.now = host, 1_800_000_000.0
        for part in (host.storage, host.space_keeper, host.space, host.ledger):
            part._clock = lambda: self.now

    async def worked(self, *handed: str, workdir: Path | None = None, became: str = "done", **files: bytes) -> tuple[Any, Any]:
        """Return a session and its commission that ended having handed over ``handed`` of the ``files``, which are given by ``<directory>__<name>``."""
        ledger = self.host.ledger
        session = await ledger.create_session(name="s", lanlan_name="Lan", project=DEFAULT_PROJECT)
        directory = self.host.paths.session_dir(session.id, DEFAULT_PROJECT)
        work = workdir or directory / "work"
        commission, _ = await ledger.create(
            lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent",
            workdir=str(work), session_dir=str(directory), session_id=session.id,
        )
        for path, data in files.items():
            place, name = path.split("__")
            at = (work if place == "work" else directory / place) / name.replace("_", ".")
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(data)
        (directory / "outputs").mkdir(parents=True, exist_ok=True)
        (directory / "transcript.jsonl").write_bytes(b"t" * 100)
        await ledger.transition(commission.id, "working")
        await self.end(commission, directory, work, *handed, became=became)
        self.age(directory, work)
        return session, await ledger.get(commission.id)

    async def end(self, commission: Any, directory: Path, work: Path, *handed: str, became: str = "done") -> None:
        taken, refused = collect_handed_files(explicit_paths=handed, allowed_roots=[directory / "outputs", work])
        assert not refused
        await self.host.ledger.transition(commission.id, became, archive_artifacts=[each.to_dict() for each in taken] or None)
        await self.host.ledger.run(lambda conn: conn.execute(
            "UPDATE sessions SET last_active_at = ?, status = 'idle' WHERE id = ?", (self.now - LONG_AGO, directory.name),
        ))

    def age(self, *directories: Path) -> None:
        for root in directories:
            for each in [root, *root.rglob("*")] if root.exists() else ():
                os.utime(each, (self.now - LONG_AGO,) * 2)

    async def seen(self, commission: Any) -> bytes | None:
        """What a page is given of the one PDF a commission handed over."""
        [item] = (await self.host.commission_artifacts(commission.id))["items"]
        given = await self.host.commission_artifact_content(commission.id, item["artifact_id"])
        return given and given[0]

    async def counted(self) -> dict[str, Any]:
        return (await self.host.storage_overview())["handed"]

    async def clean_handed(self, seen: dict[str, Any] | None = None) -> dict[str, Any]:
        """Have the files removed that a page counted: just now, or as it was given before."""
        seen = seen or await self.counted()
        return await self.host.clean_transcripts("handed", HandedSeen(seen["upto"], frozenset(each["id"] for each in seen["files"])))

    def left(self, directory: Path) -> set[str]:
        return {each.relative_to(directory).as_posix() for each in directory.rglob("*") if each.is_file()}


@pytest.fixture
async def world(tmp_path):
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM())
    await host.ledger.open()
    try:
        yield World(host)
    finally:
        await host.shutdown()


# -- the outputs of a session --------------------------------------------------------------------------


@pytest.mark.parametrize("way", ["outputs", "expired", "by itself"])
async def test_the_contract_stays_and_the_tool_output_goes(world, way):
    session, done = await world.worked("合同.pdf", outputs__合同_pdf=PDF, outputs__1_txt=SPILLED, outputs__2_txt=SPILLED)
    outputs = Path(done.session_dir) / "outputs"
    before = await world.host.storage_overview()
    [file] = before["handed"]["files"]
    assert (before["handed"]["count"], before["handed"]["bytes"], file["name"], file["bytes"]) == (1, len(PDF), "合同.pdf", len(PDF))
    # (The 100 are what was said in it.)
    assert (before["transcripts"]["outputs_count"], before["transcripts"]["outputs_bytes"]) == (1, 10_000)
    assert (before["transcripts"]["expired_count"], before["transcripts"]["expired_bytes"]) == (1, 10_100)
    assert before["transcripts"]["bytes"] == 10_100 + len(PDF) and before["reclaimable_bytes"] == 10_100

    if way == "by itself":
        await world.host.space_keeper.tidy(force=True)
        assert len(world.left(outputs)) == 3
        world.now += SPACE_UPKEEP_INTERVAL_SECONDS + 60
        await world.host.space_keeper.tidy(force=True)
    else:
        assert await world.host.clean_transcripts(way) == {
            "cleaned": 1, "freed_bytes": 10_000 if way == "outputs" else 10_100, "skipped": 0,
        }

    assert world.left(outputs) == {"合同.pdf"} and await world.seen(done) == PDF
    assert (outputs.parent / "transcript.jsonl").exists() == (way == "outputs")
    after = await world.host.storage_overview()
    assert after["handed"]["files"] == before["handed"]["files"]
    assert (after["transcripts"]["outputs_count"], after["transcripts"]["outputs_bytes"]) == (0, 0)
    if way != "outputs":
        assert (await world.host.ledger.get_session(session.id)).status == "cleared"
        assert after["transcripts"]["expired_count"] == 0 and after["reclaimable_bytes"] == 0
    # There is nothing left to clean, and it is not said that anything was.
    assert await world.host.clean_transcripts("outputs") == {"cleaned": 0, "freed_bytes": 0, "skipped": 0}


async def test_what_was_handed_over_with_an_earlier_end_or_changed_since_stays_too(world):
    _session, done = await world.worked("one.pdf", became="blocked", outputs__one_pdf=PDF, outputs__two_pdf=PDF + b"2", outputs__sub_txt=SPILLED)
    directory = Path(done.session_dir)
    outputs = directory / "outputs"
    staged = outputs / ".report_media" / "0123456789abcdef" / "from a copy.pdf"
    unlisted = outputs / ".report_media" / "fedcba9876543210" / "nobody was told.pdf"
    for each in (staged, unlisted):
        each.parent.mkdir(parents=True)
        each.write_bytes(PDF + b"3")
    await world.host.ledger.transition(done.id, "working")
    await world.end(done, directory, Path(done.workdir), "two.pdf", str(staged))
    (outputs / "one.pdf").write_bytes(b"another by now")
    await world.host.clean_transcripts("outputs")
    # By what is on record, and not by the directory it is in.
    assert world.left(outputs) == {"one.pdf", "two.pdf", ".report_media/0123456789abcdef/from a copy.pdf"}
    assert not unlisted.parent.exists()


async def test_what_is_handed_over_while_a_round_is_under_way_stays(world, monkeypatch):
    _first, _ = await world.worked("a.pdf", outputs__a_pdf=PDF, outputs__a_txt=SPILLED)
    _second, second = await world.worked(became="blocked", outputs__b_pdf=PDF, outputs__b_txt=SPILLED)
    reads: list[Any] = []
    read = handed_paths.read_handed_paths

    async def and_one_more(ledger: Any, *, after: int | None = None) -> HandedPaths:
        found = await read(ledger, after=after)
        reads.append(after)
        if after is None:
            await ledger.transition(second.id, "working")
            await world.end(second, Path(second.session_dir), Path(second.workdir), "b.pdf")
        return found

    monkeypatch.setattr(handed_paths, "read_handed_paths", and_one_more)
    assert (await world.host.clean_transcripts("outputs"))["cleaned"] == 2
    assert world.left(Path(second.session_dir) / "outputs") == {"b.pdf"}
    # The whole record is gone through once, however many sessions there are.
    assert reads.count(None) == 1 and len(reads) == 3


async def test_no_more_goes_than_the_user_was_told_of(world):
    _first, first = await world.worked("a.pdf", "b.pdf", outputs__a_pdf=PDF, outputs__b_pdf=PDF, became="blocked")
    await world.host.ledger.transition(first.id, "working")
    await world.end(first, Path(first.session_dir), Path(first.workdir))
    _busy, busy = await world.worked("c.pdf", became="blocked", outputs__c_pdf=PDF)
    seen = await world.counted()
    assert seen["count"] == 2 and {each["name"] for each in seen["files"]} == {"a.pdf", "b.pdf"}
    # The page stays as it is. Meanwhile one is handed over, and the session that was at work, and not counted, is through.
    _new, new = await world.worked("d.pdf", work__d_pdf=PDF)
    await world.host.ledger.transition(busy.id, "working")
    await world.end(busy, Path(busy.session_dir), Path(busy.workdir))
    assert await world.clean_handed(seen) == {"cleaned": seen["count"], "freed_bytes": seen["bytes"], "skipped": 0, "newer": 2}
    assert await world.seen(new) == PDF and await world.seen(busy) == PDF
    assert (await world.counted())["count"] == 2


@pytest.mark.parametrize("place", ["outputs", "work"])
async def test_one_whose_session_is_at_work_again_is_said_to_be_left(world, place):
    await world.worked("a.pdf", outputs__a_pdf=PDF)
    _session, done = await world.worked("b.pdf", **{f"{place}__b_pdf": PDF})
    seen = await world.counted()
    commission, _ = await world.host.ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent",
        workdir=done.workdir, session_dir=done.session_dir, session_id=done.session_id,
    )
    await world.host.ledger.transition(commission.id, "working")
    assert seen["count"] == 2
    assert await world.clean_handed(seen) == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 1, "newer": 0}
    assert await world.seen(done) == PDF


async def test_a_file_that_was_left_where_the_data_folder_was_is_not_said_to_be_left_over(world, tmp_path):
    session, done = await world.worked("a.pdf", outputs__a_pdf=PDF)
    # The same session, by the record: its directory was in another data folder before, and what is there is still there.
    old = tmp_path / "old" / Path(done.session_dir).relative_to(world.host.paths.root()) / "outputs"
    old.mkdir(parents=True)
    (old / "a.pdf").write_bytes(PDF)
    before, _ = await world.host.ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent",
        workdir=str(old), session_dir=str(old.parent), session_id=session.id,
    )
    await world.host.ledger.transition(before.id, "working")
    await world.end(before, old.parent, old, "a.pdf")
    seen = await world.counted()
    assert seen["count"] == 1
    assert await world.clean_handed(seen) == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 0, "newer": 0}
    assert (old / "a.pdf").exists()


async def test_one_that_was_handed_over_again_since_it_was_counted_stays(world):
    # In a working directory, as the outputs are in the test below.
    _session, done = await world.worked("a.pdf", workdir=world.host.paths.ad_hoc_work_dir("c0ffee", "t", created_at=world.now), work__a_pdf=PDF)
    seen = await world.counted()
    commission, _ = await world.host.ledger.create(
        lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent",
        workdir=done.workdir, session_dir=done.session_dir, session_id=done.session_id,
    )
    await world.host.ledger.transition(commission.id, "working")
    (Path(done.workdir) / "a.pdf").write_bytes(PDF + b"new")
    await world.end(commission, Path(done.session_dir), Path(done.workdir), "a.pdf")
    assert await world.clean_handed(seen) == {"cleaned": 0, "freed_bytes": 0, "skipped": 0, "newer": 1}
    assert (Path(done.workdir) / "a.pdf").read_bytes() == PDF + b"new"


async def test_they_are_not_removed_without_saying_which(world):
    await world.worked("a.pdf", outputs__a_pdf=PDF)
    with pytest.raises(ValueError, match="bad_ids"):
        await world.host.clean_transcripts("handed")
    assert (await world.counted())["count"] == 1


def moved(directory: Path, to: Path) -> None:
    """Move a directory and leave a link in its place, as is done where a disk is full."""
    directory.rename(to)
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(directory), str(to)], check=True, capture_output=True)
    else:
        directory.symlink_to(to, target_is_directory=True)


@pytest.mark.parametrize("linked", ["task_agents", "sessions"])
async def test_where_a_part_of_the_data_folder_is_elsewhere_the_contract_stays_as_well(world, tmp_path, linked):
    await world.worked()
    inside = world.host.paths.root() / "task_agents"
    if linked == "sessions":
        inside = inside / "projects" / DEFAULT_PROJECT / "sessions"
    moved(inside, tmp_path / "big disk")
    _session, done = await world.worked("合同.pdf", outputs__合同_pdf=PDF, outputs__a_txt=SPILLED)
    await world.host.clean_transcripts("expired")
    assert world.left(Path(done.session_dir)) == {"outputs/合同.pdf"}


async def test_what_took_the_place_of_a_file_while_they_are_cleaned_stays(world, monkeypatch):
    _first, _ = await world.worked("a.pdf", outputs__a_pdf=PDF)
    _second, again = await world.worked("b.pdf", became="blocked", outputs__b_pdf=PDF, work__c_pdf=PDF)
    read, seen = handed_paths.read_handed_paths, await world.counted()

    async def and_once_more(ledger: Any, *, after: int | None = None) -> HandedPaths:
        found = await read(ledger, after=after)
        if after is None:
            await ledger.transition(again.id, "working")
            (Path(again.session_dir) / "outputs" / "b.pdf").write_bytes(PDF + b"new")
            await world.end(again, Path(again.session_dir), Path(again.workdir), "b.pdf")
        return found

    monkeypatch.setattr(handed_paths, "read_handed_paths", and_once_more)
    # (The second is at work as the page counts, and through with it when the cleaning begins.)
    done = await world.clean_handed(seen)
    assert (done["cleaned"], done["newer"]) == (1, 1)
    assert (Path(again.session_dir) / "outputs" / "b.pdf").read_bytes() == PDF + b"new"


async def test_what_is_gone_is_told_where_the_rest_could_not_be_gone_through(world, monkeypatch):
    await world.worked("a.pdf", "b.pdf", outputs__a_pdf=PDF, work__b_pdf=PDF)

    async def unreadable(*_args: Any, **_more: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    async def nothing_to_do(*_args: Any) -> None:
        return None

    monkeypatch.setattr(world.host.storage, "_clean_one_work_dir", unreadable)
    assert await world.clean_handed() == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 1, "newer": 0}
    with pytest.raises(sqlite3.OperationalError):
        await world.clean_handed()
    # Nor is what is gone kept quiet where only the look at what is left goes wrong,
    await world.worked("e.pdf", outputs__e_pdf=PDF)
    seen = await world.counted()
    with monkeypatch.context() as only_here:
        only_here.setattr(HandedRecord, "left", unreadable)
        only_here.setattr(world.host.storage, "_clean_handed_in_work_dirs", nothing_to_do)
        assert await world.clean_handed(seen) == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 1, "newer": 0}
    # or where it is among the first that something does.
    await world.worked("c.pdf", outputs__c_pdf=PDF)
    await world.worked("d.pdf", outputs__d_pdf=PDF)
    release, let_go = world.host.space_keeper._release_files, []

    def fails_once_one_is_gone(session_id: str) -> None:
        release(session_id)
        let_go.append(session_id)
        if len(let_go) == 1:
            raise OSError("the disk is gone")

    monkeypatch.setattr(world.host.space_keeper, "_release_files", fails_once_one_is_gone)
    done = await world.clean_handed()
    assert done["cleaned"] == 1 and done["skipped"] == 1


@pytest.mark.parametrize("slow", ["the first look", "the look for what was handed over"])
async def test_by_itself_a_working_directory_is_looked_through_only_in_the_time_there_is(world, monkeypatch, slow):
    _session, done = await world.worked("a.pdf", work__a_pdf=PDF, work__a_txt=SPILLED)
    measure = storage.measure_dir

    def late(path: Path, deadline: float, **more: Any) -> storage.DirStats:
        assert deadline < float("inf")
        return measure(path, -1.0 if bool(more.get("handed")) == (slow != "the first look") else deadline, **more)

    monkeypatch.setattr(storage, "measure_dir", late)
    clean = world.host.storage._clean_one_work_dir
    assert await clean("session", DEFAULT_PROJECT, done.session_id, until=world.now) == ("scan_incomplete", 0)
    assert world.left(Path(done.workdir)) == {"a.pdf", "a.txt"}


@pytest.mark.parametrize("way", ["outputs", "expired", "work"])
async def test_nothing_is_removed_where_the_record_cannot_be_read(world, monkeypatch, way):
    _without, first = await world.worked()
    (Path(first.session_dir) / "outputs").rmdir()
    _session, done = await world.worked("a.pdf", outputs__a_pdf=PDF, outputs__a_txt=SPILLED, work__b_txt=SPILLED)
    everything = world.left(world.host.paths.root() / "task_agents")

    async def unreadable(*_args: Any) -> HandedPaths:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(handed_paths, "read_handed_paths", unreadable)
    with pytest.raises(sqlite3.OperationalError):
        if way == "work":
            await world.host.clean_work_dirs([format_work_dir_id("session", DEFAULT_PROJECT, done.session_id)])
        else:
            await world.host.clean_transcripts(way)
    # (Nor of the one before, in which there is nothing that could have been handed over.)
    assert world.left(world.host.paths.root() / "task_agents") == everything


# -- the working directories the host gives ------------------------------------------------------------


@pytest.mark.parametrize("by_hand", [True, False])
@pytest.mark.parametrize("scope", ["task", "session"])
async def test_a_working_directory_goes_but_for_what_was_handed_over(world, scope, by_hand):
    given = world.host.paths.ad_hoc_work_dir("c0ffee", "t", created_at=world.now) if scope == "task" else None
    _session, done = await world.worked("合同.pdf", workdir=given, work__合同_pdf=PDF, work__draft_txt=SPILLED)
    work = Path(done.workdir)
    listed = format_work_dir_id("task", DEFAULT_PROJECT, work.name) if scope == "task" else format_work_dir_id("session", DEFAULT_PROJECT, done.session_id)
    before = await world.host.storage_overview()
    [item] = before["work_dirs"]
    assert (item["id"], item["bytes"], item["file_count"], item["stale"]) == (listed, 5000, 1, True)
    assert before["handed"]["count"] == 1 and before["reclaimable_bytes"] == 5100

    if by_hand:
        assert await world.host.clean_work_dirs([listed]) == {"cleaned": [listed], "freed_bytes": 5000, "failed": []}
    else:
        for _ in range(2):
            await world.host.space_keeper.tidy(force=True)
            world.now += SPACE_UPKEEP_INTERVAL_SECONDS + 60

    assert world.left(work) == {"合同.pdf"} and await world.seen(done) == PDF
    after = await world.host.storage_overview()
    # It was cleaned: it is not listed as one that could be, time and again.
    assert after["work_dirs"] == [] and after["handed"]["files"] == before["handed"]["files"]
    world.age(work)
    assert await world.host.storage._clean_one_work_dir("task" if scope == "task" else "session", DEFAULT_PROJECT, work.name if scope == "task" else done.session_id) == ("nothing_else", 0)


# -- and themselves ------------------------------------------------------------------------------------


async def test_they_go_when_that_is_asked_for_and_nothing_else_does(world):
    _one, done = await world.worked("a.pdf", "b.pdf", outputs__a_pdf=PDF, outputs__a_txt=SPILLED, work__b_pdf=PDF + b"b", work__b_txt=SPILLED)
    task = world.host.paths.ad_hoc_work_dir("c0ffee", "t", created_at=world.now)
    _two, alone = await world.worked("c.pdf", workdir=task, work__c_pdf=PDF + b"cc")
    _busy, busy = await world.worked("d.pdf", became="blocked", outputs__d_pdf=PDF)
    await world.host.ledger.transition(busy.id, "working")
    own = world.host.paths.root().parent / "my own"
    _three, users = await world.worked("e.pdf", workdir=own, work__e_pdf=PDF)

    size = 3 * len(PDF) + 3
    assert (await world.host.storage_overview())["handed"] | {"upto": 0, "files": []} == {"count": 3, "bytes": size, "upto": 0, "files": []}
    assert await world.clean_handed() == {"cleaned": 3, "freed_bytes": size, "skipped": 0, "newer": 0}

    directory = Path(done.session_dir)
    assert world.left(directory) == {"outputs/a.txt", "work/b.txt", "transcript.jsonl"}
    # It had nothing else in it.
    assert not task.exists()
    assert await world.seen(alone) is None
    # Neither what is being worked on nor what is in a folder of the user's own.
    assert await world.seen(busy) == PDF and (own / "e.pdf").exists() and await world.seen(users) == PDF
    assert (await world.host.storage_overview())["handed"]["count"] == 0
    assert await world.clean_handed() == {"cleaned": 0, "freed_bytes": 0, "skipped": 0, "newer": 0}


@pytest.mark.parametrize("place", ["outputs", "work"])
async def test_of_two_files_the_one_that_is_held_open_is_said_to_be_left(world, monkeypatch, place):
    _session, done = await world.worked("a.pdf", "b.pdf", **{f"{place}__a_pdf": PDF, f"{place}__b_pdf": PDF})
    remove = os.unlink

    def held(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("b.pdf"):
            raise PermissionError(13, "in use")
        remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held)
    assert await world.clean_handed() == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 1, "newer": 0}
    assert world.left(Path(done.session_dir) / place) == {"b.pdf"}


async def test_they_are_counted_where_there_is_no_time_to_measure_the_rest(world, monkeypatch):
    from config import nekopower_settings

    await world.worked("a.pdf", "b.pdf", outputs__a_pdf=PDF, outputs__a_txt=SPILLED, work__b_pdf=PDF)
    monkeypatch.setattr(nekopower_settings, "STORAGE_SCAN_BUDGET_SECONDS", -1.0)
    seen = await world.host.storage_overview()
    assert not seen["total_whole"] and (seen["handed"]["count"], seen["handed"]["bytes"]) == (2, 2 * len(PDF))


# -- which files it is ---------------------------------------------------------------------------------


NEW = Path("/data/new place")


@pytest.mark.parametrize("place", [
    "task_agents/projects/p/sessions/s1/outputs", "task_agents/projects/p/sessions/s1/work", "task_agents/projects/p/work",
    "task_agents/dialogue/main/sessions/s1/outputs", "task_agents/dialogue/s1/outputs", "workspaces/_default/tasks/20260101-t--c1",
])
def test_a_file_is_told_by_its_place_in_the_data_folder_wherever_that_is_now(place):
    record = HandedPaths([f"/data/old/{place}/Cafe\u0301/a.pdf"])
    # (With an accent written in one sign or in two.)
    assert set(record.under(NEW / place)) == {parts_of(("Caf\u00e9", "a.pdf"))}
    assert not record.under(NEW / place.replace("s1", "s2").replace("projects/p/", "projects/q/").replace("c1", "c2").replace("dialogue/", "projects/"))
    assert not HandedPaths().under(NEW / place)


def test_a_file_of_the_users_is_not_taken_for_one_of_the_hosts_that_is_called_the_same():
    record = HandedPaths(["/home/me/p/work/report.pdf", "/home/me/s1/outputs/report.pdf", "/home/me/tasks/t1/report.pdf"])
    for place in ("task_agents/projects/p/work", "task_agents/projects/p/sessions/s1/outputs", "workspaces/_default/tasks/t1"):
        assert not record.under(NEW / place)
    assert set(record.under(Path("/home/me/p/work"))) == {("report.pdf",)}


def test_what_goes_lies_at_the_very_path_on_record():
    place = "task_agents/projects/p/sessions/s1/outputs"
    made_alike = [f"/home/me/{place}/a.pdf", f"/data/old/task_agents/projects/p/sessions/s2/work/{place}/b.pdf"]
    # (The data folder was set to a new place, and the old one is left where it was.)
    record = HandedPaths([*made_alike, f"/data/old/{place}/c.pdf", str(NEW / place / "d.pdf")])
    assert set(record.under(NEW / place)) == {("a.pdf",), ("b.pdf",), ("c.pdf",), ("d.pdf",)}
    assert set(record.surely_under(NEW / place).values()) == {("d.pdf",)}
    assert set(record.surely_under(Path("/data/old") / place).values()) == {("c.pdf",)}


def test_two_hard_links_to_one_file_are_two_files_that_were_handed_over(tmp_path):
    outputs = tmp_path / "task_agents" / "projects" / "p" / "sessions" / "s1" / "outputs"
    outputs.mkdir(parents=True)
    (outputs / "a.pdf").write_bytes(b"1")
    try:
        os.link(outputs / "a.pdf", outputs / "b.pdf")
    except OSError:
        pytest.skip("links cannot be made here")
    both = HandedPaths([str(outputs / "a.pdf"), str(outputs / "b.pdf")]).surely_under(outputs)
    assert remove_handed(outputs, tmp_path, both)[:2] == (2, 0) and not outputs.exists()


@pytest.mark.skipif(sys.platform == "darwin", reason="the two names are one there")
def test_also_where_their_names_look_the_same(tmp_path):
    outputs = tmp_path / "task_agents" / "projects" / "p" / "sessions" / "s1" / "outputs"
    outputs.mkdir(parents=True)
    names = [outputs / "\u00e9.pdf", outputs / "e\u0301.pdf"]
    names[0].write_bytes(b"1")
    try:
        os.link(*names)
    except OSError:
        pytest.skip("links cannot be made here")
    both = HandedPaths(map(str, names)).surely_under(outputs)
    assert storage.handed_there(outputs, both)[0] == 2
    assert remove_handed(outputs, tmp_path, both)[:2] == (2, 0) and not outputs.exists()


@pytest.mark.parametrize("one", [True, False])
def test_a_data_folder_whose_name_differs_in_capitals_alone_may_be_another(monkeypatch, one):
    monkeypatch.setattr(handed_paths, "_FOLDS", True)
    monkeypatch.setattr(os.path, "samefile", lambda _a, _b: one)
    place = "task_agents/projects/p/work"
    record = HandedPaths([f"/data/Neko/{place}/report.pdf"])
    assert len(record.surely_under(Path("/data/neko") / place)) == one
    assert record.under(Path("/data/neko") / place)


@pytest.mark.skipif(sys.platform == "darwin", reason="the two names are one directory there")
def test_a_directory_that_is_called_the_same_in_other_signs_is_another():
    ours, other = (NEW / f"task_agents/projects/{name}/work" for name in ("caf\u00e9", "cafe\u0301"))
    record = HandedPaths([str(ours / "report.pdf")])
    assert set(record.surely_under(ours).values()) == {("report.pdf",)} and not record.surely_under(other)
    assert record.under(ours) == record.under(other)


def test_a_file_that_is_on_record_by_two_names_is_one(tmp_path):
    outputs = tmp_path / "task_agents" / "projects" / "p" / "sessions" / "s1" / "outputs"
    outputs.mkdir(parents=True)
    (outputs / "Report.pdf").write_bytes(b"1")
    both = HandedPaths([str(outputs / "Report.pdf"), str(outputs / "report.pdf")]).surely_under(outputs)
    assert len(both) == 2 and storage.handed_there(outputs, both) == (1, 1)
    if not (outputs / "report.pdf").exists():
        # Where capitals count, the two are two.
        (outputs / "report.pdf").write_bytes(b"22")
        assert storage.handed_there(outputs, both) == (2, 3)
    assert remove_handed(outputs, tmp_path, both)[1] == 0 and not outputs.exists()


@pytest.mark.skipif(sys.platform == "darwin", reason="the two names are one file there")
def test_of_two_files_whose_names_look_the_same_only_the_one_that_was_handed_over_goes(tmp_path):
    outputs = tmp_path / "task_agents" / "projects" / "p" / "sessions" / "s1" / "outputs"
    outputs.mkdir(parents=True)
    ours, other = outputs / "\u00e9.txt", outputs / "e\u0301.txt"
    for each in (ours, other):
        each.write_bytes(b"1")
    record = HandedPaths([str(ours)])
    assert remove_handed(outputs, tmp_path, record.surely_under(outputs)) == (1, 0, 1)
    assert not ours.exists() and other.exists()
    # And in doubt both stay.
    ours.write_bytes(b"1")
    assert storage.measure_dir(outputs, float("inf"), handed=record.under(outputs)).handed_count == 2


async def test_no_file_of_another_session_goes_for_one_that_is_called_like_it(world, tmp_path):
    _victim, other = await world.worked(work__secret_txt=SPILLED, outputs__secret_txt=SPILLED)
    _session, done = await world.worked(workdir=tmp_path / "w", work__x_txt=b"x", became="blocked")
    root, alike = world.host.paths.root(), []
    for theirs in (Path(other.workdir), Path(other.session_dir) / "outputs"):
        alike.append(Path(done.workdir) / theirs.relative_to(root) / "secret.txt")
        alike[-1].parent.mkdir(parents=True)
        alike[-1].write_bytes(b"mine")
    await world.host.ledger.transition(done.id, "working")
    await world.end(done, Path(done.session_dir), Path(done.workdir), *map(str, alike))
    assert (await world.host.storage_overview())["handed"]["count"] == 0
    assert (await world.clean_handed())["cleaned"] == 0
    assert all(each.exists() for each in alike)
    assert world.left(Path(other.session_dir)) == {"work/secret.txt", "outputs/secret.txt", "transcript.jsonl"}


async def test_they_can_be_cleaned_where_the_data_folder_is_reached_by_a_link(world, tmp_path):
    _session, done = await world.worked("a.pdf", outputs__a_pdf=PDF, outputs__a_txt=SPILLED)
    link = tmp_path / "by another name"
    try:
        link.symlink_to(world.host.paths.root(), target_is_directory=True)
    except OSError:
        pytest.skip("links cannot be made here")
    outputs = link / Path(done.session_dir).relative_to(world.host.paths.root()) / "outputs"
    record = await handed_paths.read_handed_paths(world.host.ledger)
    assert set(record.under(outputs)) == set(record.surely_under(outputs).values()) == {("a.pdf",)}


async def test_what_went_is_counted_as_it_goes(world, monkeypatch):
    """Files come and go while they are cleaned: how many there were before and after is not how many went."""
    task = world.host.paths.ad_hoc_work_dir("c0ffee", "t", created_at=world.now)
    await world.worked("a.pdf", "b.pdf", workdir=task, work__a_pdf=PDF, work__b_pdf=PDF)
    (task / "a.pdf").unlink()
    seen, clean = await world.counted(), world.host.storage._clean_one_work_dir

    async def and_one_is_back(*args: Any, **more: Any) -> tuple[str, int]:
        found = await clean(*args, **more)
        task.mkdir(parents=True, exist_ok=True)
        (task / "a.pdf").write_bytes(PDF)
        return found

    monkeypatch.setattr(world.host.storage, "_clean_one_work_dir", and_one_is_back)
    assert await world.clean_handed(seen) == {"cleaned": 1, "freed_bytes": len(PDF), "skipped": 0, "newer": 1}


@pytest.mark.parametrize(("folds", "found"), [(True, 1), (False, 0)])
def test_two_names_are_one_file_only_where_capitals_do_not_count(monkeypatch, folds, found):
    monkeypatch.setattr(handed_paths, "_FOLDS", folds)
    outputs = NEW / "task_agents/projects/p/sessions/s1/outputs"
    record = HandedPaths([str(outputs / "Report.pdf")])
    assert sum(handed_paths.is_handed(outputs / name, outputs, record.under(outputs)) for name in ("report.pdf", "Report.pdf")) == 1 + found


async def test_what_was_handed_over_since_is_asked_for_without_going_through_everything(world):
    asked: list[str] = []

    class Watched:
        async def run(self, work: Any) -> Any:
            def watched(conn: sqlite3.Connection) -> Any:
                conn.set_trace_callback(asked.append)
                try:
                    return work(conn)
                finally:
                    conn.set_trace_callback(None)
            return await world.host.ledger.run(watched)

    await handed_paths.read_handed_paths(Watched(), after=7)
    asked = [each for each in asked if each.startswith("SELECT")]
    plans = await world.host.ledger.run(lambda conn: [row[3] for each in asked for row in conn.execute("EXPLAIN QUERY PLAN " + each)])
    assert [step for step in plans if "rowid>?" in step] and not [step for step in plans if step.startswith("SCAN")]


async def test_where_there_is_no_record_nothing_was_handed_over():
    assert not await HandedRecord(None).under(Path("s1/outputs"))


def given(*paths: tuple[str, ...]) -> dict[tuple[str, ...], tuple[str, ...]]:
    return {parts_of(path): path for path in paths}


def test_removing_around_what_stays_and_the_other_way_round(tmp_path):
    def tree() -> Path:
        target = tmp_path / "root" / "outputs"
        for name in ("deep/er/keep.pdf", "deep/er/go.txt", "gone/go.txt", "go.txt"):
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(b"1234")
        (target / "empty").mkdir()
        return target

    target, handed = tree(), given(("deep", "er", "keep.pdf"), ("missing.pdf",))
    assert remove_dir_safely(target, tmp_path / "root", handed=handed) == (True, 12)
    assert {each.relative_to(target).as_posix() for each in target.rglob("*")} == {"deep", "deep/er", "deep/er/keep.pdf"}
    tree()
    assert remove_handed(target, tmp_path / "root", handed) == (1, 0, 4)
    assert (target / "deep" / "er" / "go.txt").exists() and (target / "empty").is_dir()
    # With none on record there is none to remove, and not everything.
    assert remove_handed(target, tmp_path / "root", {}) == (0, 0, 0)
    assert (target / "go.txt").exists()
    assert remove_handed(target, tmp_path / "root", given(("deep", "er", "go.txt"))) == (1, 0, 4)
    assert not (target / "deep").exists() and (target / "gone" / "go.txt").exists()
    # Nothing is on record like this; it would lead to the directory the target is in.
    assert remove_handed(target, tmp_path / "root", given(("..", "outputs", "go.txt"))) == (0, 0, 0)
    with pytest.raises(ValueError, match="unsafe_path"):
        remove_handed(tmp_path / "root", tmp_path / "root", handed)


def test_a_link_that_took_the_place_of_a_file_is_no_file_that_was_handed_over(tmp_path):
    target = tmp_path / "root" / "outputs"
    target.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere.pdf"
    elsewhere.write_bytes(PDF)
    try:
        (target / "a.pdf").symlink_to(elsewhere)
    except OSError:
        pytest.skip("links cannot be made here")
    handed = given(("a.pdf",))
    assert storage.measure_dir(target, float("inf"), handed=handed).handed_count == 0
    assert remove_handed(target, tmp_path / "root", handed) == (0, 0, 0)
    assert (target / "a.pdf").is_symlink()
    assert remove_dir_safely(target, tmp_path / "root", handed=handed) == (True, 0)
    assert not target.exists() and elsewhere.read_bytes() == PDF


def test_what_cannot_be_removed_is_still_said_not_to_be(tmp_path, monkeypatch):
    target = tmp_path / "root" / "outputs"
    target.mkdir(parents=True)
    for name in ("keep.pdf", "held.txt"):
        (target / name).write_bytes(b"1")
    remove = os.unlink

    def held(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("held.txt"):
            raise PermissionError(13, "in use")
        remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held)
    assert remove_dir_safely(target, tmp_path / "root", handed=given(("keep.pdf",))) == (False, 0)

