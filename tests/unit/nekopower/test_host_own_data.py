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

"""A working directory that holds N.E.K.O's own data does not make that data its files (``_whose_data``).

What lies in the data root is asked about there as what lies outside the
working directory is, by every runtime; so is a search of a directory that
holds it. What other sessions left, what is kept for task agents and what the
session put away itself are read as ever, and in a working directory that
does not hold the data root nothing changes.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from config.prompts import prompts_nekopower_sessions as words
from config.prompts.prompts_nekopower_space import SPACE_WRITE_REFUSED
from nekopower.acp.permissions import CallFacts, requests_of
from nekopower.host.permissions import DENIED_BY_SETTINGS
from nekopower.runtime.permissions import classify, default_permission_decision
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import scripts_by_commission, wait_status, wait_until
from tests.unit.nekopower.test_host_session_messages import _gate, _k, _let_go
from tests.unit.nekopower.test_host_space_wiring import _dispatch, _host, _report, hosts  # noqa: F401

RUNTIMES = ("builtin", "dsh", "claude")
YES, ASK, NO = "allowed", "asked", "refused"


class _Place:
    """A host whose data root lies in a folder (``docs``), a session at work, and one that is done."""

    def __init__(self, host: Any, docs: Path, live: Any, other: Any, own: Any) -> None:
        self.host, self.docs, self.live, self.other, self.own = host, docs, live, other, own
        self.data = docs / "N.E.K.O"
        self.asked: list[Any] = []
        self.answer = "deny"
        record, kept = Path(other.session_dir), self.data / "nekopower"
        self.files = {
            "plain": docs / "project" / "a.txt",
            "settings": self.data / "config" / "core.json",
            "ledger": kept / "kept.db",
            "record": record / "transcript.jsonl",
            "left": record / "outputs" / "1.txt",
            "worked on": Path(other.workdir) / "index.html",
            "own output": Path(own.session_dir) / "outputs" / "1.txt",
            "space": kept / "task_agent_space" / "MEMORY.md",
            "memory": self.data / "memory" / "Lan" / "facts.json",
            "outside": docs.parent / "elsewhere" / "x.txt",
        }
        for path in self.files.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text("x", encoding="utf-8")
        self.folders = {name: path.parent for name, path in self.files.items()}
        self.folders.update({"work": docs, "data root": self.data, "sessions": record.parent})

        async def asker(_commission_id: str, ask: Any) -> str:
            self.asked.append(ask)
            return self.answer if isinstance(self.answer, str) else await self.answer()

        host.permissions.set_asker(asker)

    def requests(self, runtime: str, tool: str, path: Path, work: Path) -> list[dict[str, Any]]:
        """What the runtime asks the host about a call, as its own code has it."""
        if runtime == "claude":
            # An agent of another maker lists a folder as a call that reads.
            kind = {"read": "read", "glob": "read", "grep": "search", "write": "edit"}[tool]
            return requests_of(CallFacts(title="x", kind=kind, locations=[str(path)]), str(work))
        request = classify(
            tool, {"path" if tool in ("grep", "glob") else "file_path": str(path)}, work, readable=(Path(self.own.session_dir) / "outputs",),
        )
        more = {"private_route": True} if runtime == "dsh" else {}
        return [{**request.to_json(), "default": default_permission_decision(request), **more}]

    async def rule(self, runtime: str, tool: str, path: Path, work: Path | None = None) -> tuple[str, str | None]:
        """How a call is ruled on, and why where it is refused."""
        self.asked.clear()
        was, self.live.runtime_name = self.live.runtime_name, runtime
        try:
            ruled = [
                await self.host.task_agents._cb_permission(self.live.session_id, request)
                for request in self.requests(runtime, tool, path, work or self.docs)
            ]
        finally:
            self.live.runtime_name = was
        if self.asked:
            return ASK, None
        return (YES, None) if all(each["allow"] for each in ruled) else (NO, next(each["reason"] for each in ruled if not each["allow"]))

    async def table(self, tool: str, names: Any, work: Path | None = None) -> dict[str, str | tuple[str, ...]]:
        """How each place is ruled on: one word where all runtimes are ruled on alike, else one for each of ``RUNTIMES``."""
        places = self.files if tool in ("read", "write") else self.folders
        rows: dict[str, str | tuple[str, ...]] = {}
        for name in names:
            row = tuple([(await self.rule(runtime, tool, places[name], work))[0] for runtime in RUNTIMES])
            rows[name] = row[0] if len(set(row)) == 1 else row
        return rows


@pytest.fixture
async def place(hosts, tmp_path):  # noqa: F811
    docs = tmp_path / "docs"
    (docs / "N.E.K.O").mkdir(parents=True)
    go, wait = _gate()
    scripts = {
        _k("build the site"): ScriptedLLM([_report("ready", "one")]),
        _k("paint the fence"): ScriptedLLM([[wait, call("glob", {"pattern": "*.none"}), finish("tool_calls")], _report("ready", "two")]),
    }
    host = _host(hosts, docs / "N.E.K.O", scripts_by_commission(scripts))
    done = await wait_status(host, (await _dispatch(host, "build the site")).commission_id, "done")
    await _let_go(host)
    receipt = await _dispatch(host, "paint the fence")
    await wait_until(lambda: len(scripts[_k("paint the fence")].requests) == 1, what="the run under way")
    mine = await host.ledger.get(receipt.commission_id)
    yield _Place(
        host, docs, host.task_agents._sessions[mine.id],
        await host.ledger.get_session(done.session_id), await host.ledger.get_session(mine.session_id),
    )
    go.set()


async def _another_works_in(place: _Place, folder: Path) -> None:
    await place.host.ledger.create_session(name="wide", lanlan_name="Lan", kind="single", workdir=str(folder))


@pytest.mark.parametrize("shared", [False, True], ids=["alone", "another session works there too"])
async def test_the_data_root_in_a_working_directory_is_asked_about_as_what_lies_outside_is(place, shared) -> None:
    if shared:
        await _another_works_in(place, place.docs)
    assert await place.table("read", place.files) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": NO, "left": YES, "worked on": YES,
        "own output": YES, "space": YES, "memory": ASK, "outside": ASK,
    }
    assert await place.table("grep", place.folders) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": NO, "left": YES, "worked on": YES,
        "own output": YES, "space": YES, "memory": ASK, "outside": ASK, "work": ASK, "data root": ASK, "sessions": ASK,
    }
    # Names alone are listed; an agent of another maker does not say that it is no more than that.
    assert await place.table("glob", place.folders) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": (YES, YES, NO), "left": YES, "worked on": YES,
        "own output": YES, "space": YES, "memory": ASK, "outside": ASK, "work": (YES, YES, ASK), "data root": ASK, "sessions": ASK,
    }
    assert await place.table("write", place.files) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": NO, "left": NO, "worked on": NO,
        "own output": ASK, "space": NO, "memory": ASK, "outside": ASK,
    }
    # Why, where it is refused, is what it was.
    assert await place.rule("claude", "read", place.files["record"]) == (NO, words.SESSION_RECORD_READ_REFUSED)
    assert await place.rule("claude", "grep", place.folders["record"]) == (NO, words.SESSION_RECORD_SEARCH_REFUSED)
    assert await place.rule("claude", "write", place.files["left"]) == (NO, words.SESSION_WRITE_REFUSED)
    assert await place.rule("claude", "write", place.files["space"]) == (NO, SPACE_WRITE_REFUSED)


@pytest.mark.parametrize("shared", [False, True], ids=["alone", "another session works in the folder that holds it"])
async def test_in_any_other_working_directory_nothing_changes(place, shared) -> None:
    """That another session works in a folder that holds the data root does not make that what it left."""
    if shared:
        await _another_works_in(place, place.docs)
    work = place.docs / "project"
    assert await place.table("read", place.files, work) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": NO, "left": YES, "worked on": YES,
        "own output": YES if shared else (YES, YES, ASK), "space": YES, "memory": ASK, "outside": ASK,
    }
    # (A search of a folder that holds records, in a place of another session, is refused as it was.)
    above = NO if shared else ASK
    assert await place.table("grep", place.folders, work) == {
        "plain": YES, "settings": ASK, "ledger": above, "record": NO, "left": YES, "worked on": YES,
        "own output": YES if shared else (YES, YES, ASK), "space": YES, "memory": ASK, "outside": ASK,
        "work": above, "data root": above, "sessions": above,
    }
    assert await place.table("write", place.files, work) == {
        "plain": YES, "settings": ASK, "ledger": ASK, "record": NO, "left": NO, "worked on": NO,
        "own output": ASK, "space": NO, "memory": ASK, "outside": ASK,
    }


async def test_a_folder_of_the_data_root_to_work_in_is_worked_in_as_ever_but_for_the_memory(place) -> None:
    # By default a task agent works in there, and one that writes a plugin does.
    for work in (Path(place.own.workdir), place.data / "plugin_dev" / "mine"):
        work.mkdir(parents=True, exist_ok=True)
        (work / "a.txt").write_text("x", encoding="utf-8")
        for runtime in RUNTIMES:
            for tool, path in (("read", work / "a.txt"), ("glob", work), ("grep", work), ("write", work / "a.txt")):
                assert await place.rule(runtime, tool, path, work) == (YES, None), (runtime, tool, path)
    for work in (place.data / "memory", place.data / "memory" / "Lan"):
        for tool in ("read", "glob", "grep", "write"):
            path = place.files["memory"] if tool in ("read", "write") else work
            assert await place.rule("builtin", tool, path, work) == (ASK, None), (tool, work)


async def test_what_is_kept_elsewhere_is_told_by_where_it_leads(place, tmp_path, monkeypatch) -> None:
    """The memory may be a link to another drive, and sessions stay where they were when the data root is moved."""
    big = tmp_path / "big"
    (big / "memory" / "Lan").mkdir(parents=True)
    (big / "memory" / "Lan" / "facts.json").write_text("x", encoding="utf-8")
    link = tmp_path / "linked memory"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(big / "memory"), str(link))
    else:
        link.symlink_to(big / "memory", target_is_directory=True)
    monkeypatch.setattr(place.host.paths, "memory_dir", lambda: link)
    assert await place.rule("builtin", "read", big / "memory" / "Lan" / "facts.json", big) == (ASK, None)
    assert await place.rule("builtin", "grep", big, big) == (ASK, None)
    assert await place.rule("builtin", "glob", big, big) == (YES, None)
    # A folder with the sessions of an earlier data root: the built-in search leaves their records out by itself.
    old = tmp_path / "old"
    kept = old / "nekopower" / "task_agents" / "projects" / "_daily" / "sessions"
    (kept / "s-old").mkdir(parents=True)
    await place.host.ledger.create_session(name="old", lanlan_name="Lan", kind="single", session_dir=str(kept / "s-old"))
    (old / "notes").mkdir()
    for each in (old, kept):
        assert [(await place.rule(runtime, "grep", each, old))[0] for runtime in RUNTIMES] == [YES, ASK, ASK], each
    for tool in ("grep", "glob"):
        assert await place.rule("claude", tool, kept / "s-old", old) == (NO, words.SESSION_RECORD_SEARCH_REFUSED)
        assert await place.rule("claude", tool, old / "notes", old) == (YES, None)


async def test_what_stayed_where_the_data_root_was_moved_away_from_is_asked_about_too(place, tmp_path, monkeypatch) -> None:
    """The sign-ins and the cloud saves are kept there, and a folder that holds them may be chosen to work in."""
    home = tmp_path / "home"
    stayed = home / "AppData" / "N.E.K.O"
    for name in ("state/familiar_accounts/a.json", "cloudsave/memory/Lan/facts.json"):
        path = stayed / name
        path.parent.mkdir(parents=True)
        path.write_text("x", encoding="utf-8")
        monkeypatch.setattr(place.host.paths, "data_roots", lambda: (place.data, stayed))
        for runtime in RUNTIMES:
            for tool, where in (("read", path), ("write", path), ("grep", path.parent), ("grep", home)):
                assert await place.rule(runtime, tool, where, home) == (ASK, None), (runtime, tool, where)
    (home / "a.txt").write_text("x", encoding="utf-8")
    assert await place.rule("claude", "read", home / "a.txt", home) == (YES, None)
    # That a session works in a folder that holds it does not make it what that session left.
    await _another_works_in(place, home)
    assert await place.rule("builtin", "read", stayed / "state" / "familiar_accounts" / "a.json", place.docs / "project") == (ASK, None)


def test_the_host_goes_by_both_places_the_data_is_kept_in(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from nekopower.host.paths import HostPaths

    moved, stayed = tmp_path / "moved", tmp_path / "stayed"
    manager = SimpleNamespace(app_docs_dir=moved, anchor_root=stayed, memory_dir=moved / "memory")
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda **_more: manager)
    assert HostPaths().data_roots() == (moved, stayed) and HostPaths().memory_dir() == moved / "memory"
    manager.anchor_root = moved
    assert HostPaths().data_roots() == (moved,)


async def test_another_way_of_writing_the_same_place_is_asked_about_as_well(place, monkeypatch) -> None:
    """On a disk that takes no notice of case, or of how an accent is written, it is the same file."""
    import unicodedata

    from nekopower.host.task_agents import callbacks
    from nekopower.runtime import permissions

    def within(target: str, root: str) -> bool:
        return target == root or target.startswith(root.rstrip(os.sep) + os.sep)

    # As a system resolves paths that does not say them in one way, and compares them as they are (macOS; Windows does not).
    for module in (callbacks, permissions):
        monkeypatch.setattr(module, "real_path", os.path.abspath)
        monkeypatch.setattr(module, "lies_within", within)
    named = place.docs / unicodedata.normalize("NFC", "caf\u00e9") / "N.E.K.O"
    monkeypatch.setattr(place.host.paths, "data_roots", lambda: (named, place.data))
    for path in (
        place.docs / "n.e.k.o" / "memory" / "Lan" / "facts.json",
        place.docs / "n.e.k.o" / "config" / "core.json",
        place.docs / unicodedata.normalize("NFD", "caf\u00e9") / "N.E.K.O" / "a.json",
    ):
        for tool in ("read", "write"):
            assert await place.rule("claude", tool, path) == (ASK, None), (tool, path)
    # What is only like a session's place is not taken for what it left.
    left = place.files["left"]
    assert await place.rule("claude", "read", left) == (YES, None)
    assert (await place.rule("claude", "read", Path(str(left).replace("outputs", "OUTPUTS").replace("sessions", "SESSIONS"))))[0] == ASK


async def test_a_changed_dsh_is_given_none_of_it_as_nothing_from_outside(place, monkeypatch) -> None:
    """Not asked about: what else hears of what it reads is not known (``private_route``)."""
    from types import SimpleNamespace

    from nekopower.dsh.provider import CAPABILITIES

    agents = place.host.task_agents
    monkeypatch.setattr(agents._runtimes, "driver_for", lambda _name: SimpleNamespace(capabilities=CAPABILITIES))
    place.live.model = place.live.model or ("http://127.0.0.1", "m")

    async def begins(name: str, **more: Any) -> bool:
        place.asked.clear()
        request = classify("read", {"file_path": str(place.files[name])}, place.docs).to_json()
        payload = {**request, "phase": "begin", "scope_ref": "0" * 64, **more}
        return (await agents._cb_native_execution_action(place.live.session_id, payload)).get("allow") is True

    await place.host.permission_store.set_mode("managed_delivery", "allow")
    assert (await begins("plain"), await begins("memory"), place.asked) == (True, False, [])
    assert (await begins("memory", private_route=True), len(place.asked)) == (False, 1)


async def test_no_setting_has_it_asked_about_less_than_either_kind_of_place(place) -> None:
    settings, memory = place.host.permission_store, place.files["memory"]
    for inside, outside, ruled in (
        ("auto", "allow", (YES, None)),
        ("always_ask", "allow", (ASK, None)),
        ("deny", "allow", (NO, DENIED_BY_SETTINGS)),
        ("allow", "always_ask", (ASK, None)),
        ("allow", "deny", (NO, DENIED_BY_SETTINGS)),
    ):
        await settings.set_mode("workdir_files", inside)
        await settings.set_mode("outside_read", outside)
        for runtime in RUNTIMES:
            assert await place.rule(runtime, "read", memory) == ruled, (inside, outside, runtime)


async def test_what_is_forbidden_while_the_question_is_open_stays_forbidden(place) -> None:
    async def forbid() -> str:
        await place.host.permission_store.set_mode("workdir_files", "deny")
        return "once"

    (request,) = place.requests("claude", "read", place.files["memory"], place.docs)
    place.answer = "once"
    assert (await place.host.task_agents._cb_permission(place.live.session_id, request))["allow"] is True
    place.answer = forbid
    assert await place.host.task_agents._cb_permission(place.live.session_id, request) == {"allow": False, "reason": DENIED_BY_SETTINGS}


async def test_a_yes_for_the_session_is_over_once_either_rule_was_tightened(place, monkeypatch) -> None:
    """Also when that was undone since, as it is for a rule that stands alone."""
    from types import SimpleNamespace

    from nekopower.dsh.provider import CAPABILITIES

    agents, settings = place.host.task_agents, place.host.permission_store
    monkeypatch.setattr(agents._runtimes, "driver_for", lambda name: SimpleNamespace(capabilities=CAPABILITIES) if name == "dsh" else None)
    for runtime in ("builtin", "dsh"):
        for rule in ("workdir_files", "outside_read"):
            place.answer = "session"
            assert await place.rule(runtime, "read", place.files["memory"]) == (ASK, None), (runtime, rule)
            place.answer = "deny"
            assert await place.rule(runtime, "read", place.files["memory"]) == (YES, None), (runtime, rule)
            # Another file of it was not allowed with that one.
            assert await place.rule(runtime, "read", place.files["settings"]) == (ASK, None), (runtime, rule)
            await settings.set_mode(rule, "deny")
            await settings.set_mode(rule, "auto")
            assert await place.rule(runtime, "read", place.files["memory"]) == (ASK, None), (runtime, rule)


async def test_the_question_says_where_and_that_it_is_nekos_own(place) -> None:
    for tool, path, category in (
        ("read", place.files["memory"], "outside_read"), ("grep", place.docs, "outside_read"), ("write", place.files["settings"], "outside_write"),
    ):
        assert (await place.rule("claude", tool, path))[0] == ASK
        (ask,) = place.asked
        assert (ask.category, ask.detail["path"], ask.detail.get("own_data")) == (category, str(path), True)
    # A yes to it is none to everything outside from now on: that is not offered, and not taken for one.
    offered = {}
    for name in ("memory", "outside"):
        assert (await place.rule("builtin", "read", place.files[name]))[0] == ASK
        offered[name] = place.asked[0].options
    assert offered == {"memory": ("session", "once", "deny"), "outside": ("always", "session", "once", "deny")}
    place.answer = "always"
    assert (await place.rule("builtin", "read", place.files["memory"]))[0] == ASK
    assert await place.host.permission_store.configured_mode("outside_read") == "auto"
    place.answer = "deny"
    # Of what is merely outside it says nothing of the kind.
    assert (await place.rule("claude", "read", place.files["outside"]))[0] == ASK
    assert "own_data" not in place.asked[0].detail


async def test_after_a_compaction_it_is_read_again_only_where_reading_outside_is_allowed(place) -> None:
    agents = place.host.task_agents
    agents._session_workdirs[place.live.commission_id] = str(place.docs)
    plain, memory = str(place.files["plain"]), str(place.files["memory"])

    async def again() -> list[str]:
        return (await agents._cb_refresh_space_brief(place.live.session_id, {"filter_reread_paths": [plain, memory]}))["allowed_paths"]

    await place.host.permission_store.set_mode("managed_delivery", "allow")
    assert await again() == [plain]
    await place.host.permission_store.set_mode("outside_read", "allow")
    assert await again() == [plain, memory]
    await place.host.permission_store.set_mode("workdir_files", "always_ask")
    assert await again() == []


async def test_a_task_agent_is_not_started_among_it_by_one_whose_directory_holds_it(place) -> None:
    from dataclasses import replace

    parent = replace(await place.host.ledger.get(place.live.commission_id), workdir=str(place.docs))
    child = place.host.task_agents._child_workdir
    assert await child(parent, "project") == str(place.docs / "project")
    for inside in ("N.E.K.O/config", "N.E.K.O/memory/Lan", "N.E.K.O", "../elsewhere"):
        assert await child(parent, inside) == str(place.docs), inside
    # One that works in the data root, as by default, has its own working in its folders as ever.
    parent = replace(parent, workdir=place.own.workdir)
    assert await child(parent, "part") == str(Path(place.own.workdir) / "part")


async def test_what_a_session_put_away_itself_is_read_back_wherever_that_is(place) -> None:
    """dsh keeps such results in its own home, which lies in the data root: only its driver knows whose they are."""
    spill = place.data / "nekopower" / "dsh" / "home" / "spill"
    for name in ("own", "another"):
        (spill / name).mkdir(parents=True)
        (spill / name / "1.txt").write_text("x", encoding="utf-8")
    rule = place.host.task_agents._cb_permission
    place.live.runtime_name = "dsh"
    for tool, key in (("read", "file_path"), ("grep", "path")):
        for name, allowed in (("own", True), ("another", False)):
            path = spill / name / "1.txt" if tool == "read" else spill / name
            request = classify(tool, {key: str(path)}, place.docs, readable=(spill / "own",)).to_json()
            assert request["category"] == "workdir_files" and request.get("own_output", False) is allowed
            assert (await rule(place.live.session_id, request))["allow"] is allowed, (tool, name)
    # Written there, it is as anything written in the data root is.
    request = classify("write", {"file_path": str(spill / "own" / "1.txt")}, place.docs, readable=(spill / "own",)).to_json()
    assert "own_output" not in request and (await rule(place.live.session_id, request))["allow"] is False
    place.live.runtime_name = "builtin"
