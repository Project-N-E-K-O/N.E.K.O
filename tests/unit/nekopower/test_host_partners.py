"""A task agent asks another kind of agent in for a part of its work (design document ``06``).

Who may be asked in is what the user registered for the session, and
nothing else; a session without any reads nothing of it. The one that is
asked in runs in a runtime of its own, the fake agent here, and what it
hands back wakes the one that asked, whichever runtime either is in.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config import nekopower_settings
from nekopower import runtime_drivers
from nekopower.acp.catalog import Detect, Kind
from nekopower.host.templates import builtin_templates
from tests.unit.nekopower.fake_kinds import REPORT, FakeKind
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    let_go,
    make_host,
    scripted_runtime,
    wait_status,
    wait_until,
)
from tests.unit.nekopower.test_host_task_agents import Parent

pytestmark = pytest.mark.integration_serial

HEADERS = {TOKEN_HEADER: "a-token"}
STARTER = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="none", asks_before="writes_and_commands", resume=True)
PARTNER = Kind(id="other", display="Other", detect=Detect(names=("other-acp",)), usage="none", asks_before="writes_and_commands", resume=True)
HAND = {"partner": "other", "description": "look at the header", "prompt": "Look at the header."}


class Desk:
    """A host with two fake kinds beside its own runtimes, its console, and what the user was asked."""

    def __init__(self, host: Any, client: Any, starter: FakeKind, partner: FakeKind, script: list[ScriptedLLM]) -> None:
        self.host, self.client, self.starter, self.partner, self.script = host, client, starter, partner, script
        self.asked: list[Any] = []
        self.answer = "once"

    async def json(self, method: str, path: str, status: int = 200, **more: Any) -> dict[str, Any]:
        got = await self.client.request(method, f"/console{path}", **more)
        assert got.status_code == status, got.text
        return got.json() if status == 200 else got.json()["detail"]

    async def familiar(self, name: str, runtime: str, partners: Any = None, **more: Any) -> str:
        body = {"name": name, "runtime": runtime, **({"partners": partners} if partners else {}), **more}
        return (await self.json("POST", "/familiars", json=body))["session_id"]

    async def given(self, session_id: str, text: str) -> str:
        await wait_until(lambda: not self.host.task_agents.running, what="the session being released")
        # (A step of the fake agent is a line of its own, which the first of what it is given is not.)
        return await self.host.commission_in_session(session_id, "please\n" + text)

    async def children(self, commission_id: str) -> list[Any]:
        return await self.host.ledger.select(parent_id=commission_id)

    async def over(self, commission_id: str, status: str = "done") -> Any:
        return await wait_status(self.host, commission_id, status, timeout=30)

    async def closed(self, commission_id: str) -> None:
        """End the process of the agent that asks, with the session of a commission, once nothing is at work in it."""
        runtime = self.host.task_agents.runtime_instance("fake")
        async with asyncio.timeout(20):
            while not await runtime.let_go_of("own"):
                await asyncio.sleep(0.02)
        await wait_until(lambda: commission_id not in self.host.task_agents._sessions, what="the session being released")

    async def turns(self, session_id: str) -> list[dict[str, Any]]:
        return (await self.json("GET", f"/sessions/{session_id}/journal"))["entries"]


@pytest.fixture
async def at(tmp_path: Path, monkeypatch) -> Any:
    starter, partner = FakeKind(STARTER, tmp_path), FakeKind(PARTNER, tmp_path)
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **more: (*shipped(*args, **more), starter, partner))
    script: list[ScriptedLLM] = []
    host = make_host(
        tmp_path, None, runtime_factory=scripted_runtime(lambda spec: script.pop(0)),
        task_agent_model=fake_model, decision_llm=FakeDecisionLLM(),
    )

    async def get_host() -> Any:
        return host

    async def character() -> str | None:
        return "Lan"

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: "a-token", character=character))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers=HEADERS) as client:
        desk = Desk(host, client, starter, partner, script)

        async def ask(_commission: Any, question: Any) -> str:
            desk.asked.append(question)
            return desk.answer

        host.permissions.set_asker(ask)
        yield desk
    await let_go(host)
    await host.shutdown()


def _hands(**more: Any) -> str:
    """The step of a fake agent that hands a part over."""
    return "!host hand_to_partner " + json.dumps({**HAND, **more})


def _calls(**more: Any) -> list[Any]:
    """The turn of a scripted model that does the same, through the gateway."""
    return [call("capability_call", {"name": "hand_to_partner", "arguments": {**HAND, **more}}, "call-hand"), finish("tool_calls")]


def _withhold_from(manager: Any, monkeypatch: Any, template_of: Any) -> Any:
    """A step of a scripted model by which its session is of another template from then on."""
    async def step() -> None:
        monkeypatch.setattr(manager, "_template_of", template_of)

    return step


def _done(summary: str = "all of it") -> list[Any]:
    return [call("report", {"status": "ready", "summary": summary}, "call-report"), finish("tool_calls")]


# ---------------------------------------------------------------------------
# Told and started
# ---------------------------------------------------------------------------


async def test_an_agent_of_one_kind_hands_a_part_to_one_of_another_and_goes_on_with_what_it_brings_back(at: Desk, tmp_path: Path) -> None:
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other", "note": "knows the front end"}])
    begin = tmp_path / "begin"
    part = f"Look at the header.\n!until {begin}\n!{REPORT}"
    commission_id = await at.given(session_id, "fix the shop\n" + _hands(prompt=part) + "\n!say handed over")
    # It ends its turn and waits, with one at work for it: not done.
    await wait_until(lambda: (live := at.host.task_agents._sessions.get(commission_id)) is not None and live.idle, what="its turn ending")
    row = next(item for item in (await at.json("GET", "/sessions"))["sessions"] if item["id"] == session_id)
    assert row["subagents_running"] == 1 and row["commission"]["status"] == "working"
    begin.touch()
    done = await at.over(commission_id)
    (child,) = await at.children(commission_id)
    assert (done.runtime, child.runtime, child.status) == ("fake", "other", "done")

    first, second = (row["text"] for row in at.starter.record("session/prompt"))
    # Who there is and how it is asked in, before the commission; and the tools to do it with.
    assert "- other: Other, on the user's own account there. The user says: knows the front end" in first
    assert first.index("- other: Other") < first.index("fix the shop")
    (opened,) = at.starter.record("session/new")
    assert {"hand_to_partner", "message_partner", "stop_partner"} <= set(opened["services"]["host"])
    # Nothing of the task agents it has no tool to start.
    assert "Presets for subagent" not in first
    # It ended its turn; what the other handed back began the next.
    assert second.startswith("[child task agent agent-1 finished: completed]") and "not the user's words" in second
    # The one that was asked in is told its part and nothing of partners, and has no way to ask anyone in.
    (part,) = (row["text"] for row in at.partner.record("session/prompt"))
    assert "Look at the header." in part and "hand_to_partner" not in part
    (theirs,) = at.partner.record("session/new")
    assert not {"hand_to_partner", "subagent"} & set(theirs["services"]["host"])

    # In the journal: the call that started it, with the one it started on it; and what that one
    # handed back, as the first thing of the turn it began.
    entries = await at.turns(session_id)
    (step,) = [item for item in entries if item["type"] == "tool"]
    assert (step["tool"], step["tool_kind"], step["subject"]) == ("hand_to_partner", "agent", "look at the header")
    assert (step["child"]["session_id"], step["child"]["runtime"], step["child"]["state"]) == (child.session_id, "other", "done")
    turns = [item["id"] for item in entries if item["type"] == "turn"]
    (back,) = [item for item in entries if item["type"] == "notice"]
    assert (back["code"], back["level"], back["detail"], back["turn"]) == ("child_result", "info", "done", turns[1])
    assert back["params"] == {"name": step["child"]["name"], "session_id": child.session_id, "runtime": "other", "status": "done"}
    assert len(turns) == 2 and [item for item in entries if item["turn"] == turns[1]][1] == back


async def test_the_built_in_runtime_asks_a_partner_in_with_the_call_tool_it_has_anyway(at: Desk) -> None:
    session_id = await at.familiar("Shop site", "builtin", [{"runtime": "other"}])
    llm = Parent([_calls(), _done()])
    at.script.append(llm)
    commission_id = await at.given(session_id, "fix the shop")
    assert (await at.over(commission_id)).runtime == "builtin"
    (child,) = await at.children(commission_id)
    assert (child.runtime, child.status, child.name) == ("other", "done", "agent-1")
    told = json.dumps(llm.requests[0])
    assert "- other: Other, on the user's own account there." in told and "capability_call with name" in told
    # The definitions of its tools are what they were: nothing of partners among them.
    answered = json.dumps(llm.requests[1])
    assert "started agent-1 (Other)" in answered

    # The journal shows it as any task agent that is started, on the call that started it.
    (step,) = [item for item in await at.turns(session_id) if item["type"] == "tool" and item["call_id"] == "call-hand"]
    assert (step["tool_kind"], step["subject"]) == ("agent", "look at the header")
    assert (step["child"]["session_id"], step["child"]["runtime"]) == (child.session_id, "other")


@pytest.mark.parametrize("runtime", ["builtin", "fake"])
async def test_a_session_without_partners_reads_nothing_of_them(at: Desk, runtime: str) -> None:
    llm = ScriptedLLM([_done()])
    at.script.append(llm)
    await at.over(await at.given(await at.familiar("Shop site", runtime), "fix the shop"))
    if runtime == "builtin":
        assert "hand_to_partner" not in json.dumps(llm.requests) and "ask in" not in json.dumps(llm.requests)
        return
    (prompt,), (opened,) = at.starter.record("session/prompt"), at.starter.record("session/new")
    assert "hand_to_partner" not in prompt["text"] and "ask in" not in prompt["text"] and set(opened["services"]["host"]) == {"note_lesson", "report", "web_search"}


async def test_one_taken_away_meanwhile_is_there_till_the_commission_is_over(at: Desk) -> None:
    """What a commission was told holds for it, also where it is taken up again in a session opened anew."""
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    first = await at.given(session_id, "!host report " + json.dumps({"status": "waiting", "summary": "which shop?"}))
    await at.over(first, "waiting_user")
    await at.json("PUT", f"/familiars/{session_id}/partners", json={"partners": [{"runtime": "builtin"}]})
    await at.closed(first)
    assert await at.host.answer(first, "the one in web/\n" + _hands(prompt="Look there.")) is not None
    await at.over(first)
    assert [child.runtime for child in await at.children(first)] == ["other"]
    refused = await at.given(session_id, _hands())
    await at.over(refused)
    answer = at.starter.record("host-call")[-1]
    assert answer["failed"] and "(builtin)" in answer["text"] and await at.children(refused) == []


async def test_partners_registered_meanwhile_hold_from_the_next_commission_on(at: Desk) -> None:
    session_id = await at.familiar("Shop site", "fake")
    first = await at.given(session_id, "!host report " + json.dumps({"status": "waiting", "summary": "which shop?"}))
    await at.over(first, "waiting_user")
    said = await at.json("PUT", f"/familiars/{session_id}/partners", json={"partners": [{"runtime": "other"}]})
    assert said["applies"] == "next_commission"
    # Taken up again in a session opened anew, the one it was at goes on as it was told.
    await at.closed(first)
    assert await at.host.answer(first, "the one in web/") is not None
    await at.over(first)
    assert "hand_to_partner" not in at.starter.record("session/resume")[-1]["services"]["host"]

    await at.over(await at.given(session_id, "now the footer"))
    assert "- other: Other" in at.starter.record("session/prompt")[-1]["text"]
    assert "hand_to_partner" in at.starter.record("session/resume")[-1]["services"]["host"]


# ---------------------------------------------------------------------------
# What is asked and what is refused
# ---------------------------------------------------------------------------


async def test_allowed_always_a_kind_is_asked_about_once_in_a_project_and_only_that_kind_there(at: Desk) -> None:
    at.answer = "always"
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    for _ in range(2):
        await at.over(await at.given(session_id, _hands()))
    (asked,) = at.asked
    assert (asked.category, asked.detail["runtime"], asked.detail["partner"]) == ("open_session", "other", "Other")
    assert asked.detail["title"] == "look at the header" and asked.detail["by"]
    # In another project, it is asked again: the setting itself, which is about more than this, is as it was.
    assert await at.host.permission_store.mode("open_session") == "first_ask"
    await at.over(await at.given(await at.familiar("Garden", "fake", [{"runtime": "other"}]), _hands()))
    assert len(at.asked) == 2


@pytest.mark.parametrize(("answer", "asked"), [("once", 3), ("session", 2)])
async def test_an_answer_covers_no_more_than_it_says(at: Desk, answer: str, asked: int) -> None:
    """Once is this once; this session is the commission it was asked for, however many parts it hands out."""
    at.answer = answer
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    await at.over(await at.given(session_id, _hands() + "\n" + _hands(prompt="Look again.")))
    await at.over(await at.given(session_id, _hands()))
    assert len(at.asked) == asked


@pytest.mark.parametrize(("answer", "started"), [("deny", 0), ("session", 2)])
async def test_what_the_user_said_holds_till_the_commission_is_over(at: Desk, tmp_path: Path, answer: str, started: int) -> None:
    """Its session is closed while it waits, and opened anew to go on."""
    at.answer, begin = answer, tmp_path / "begin"
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    part = _hands(prompt=f"Look.\n!until {begin}\n!{REPORT}")
    first = await at.given(session_id, part + "\n!host report " + json.dumps({"status": "waiting", "summary": "which shop?"}))
    await at.over(first, "waiting_user")
    await at.closed(first)
    await at.host.answer(first, "the one in web/\n" + part)
    await wait_until(lambda: len(at.starter.record("host-call")) == 3, what="its trying once more")
    begin.touch()
    await at.over(first)
    assert len(at.asked) == 1 and len(await at.children(first)) == started
    # Of the next one, the user is asked again.
    await at.over(await at.given(session_id, _hands()))
    assert len(at.asked) == 2


async def test_the_settings_have_the_last_word_on_who_is_asked_in(at: Desk) -> None:
    at.answer = "always"
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    await at.over(await at.given(session_id, _hands()))
    store = at.host.permission_store
    # Asked every time: also of one that was allowed for good, and then no such answer is on offer.
    await store.set_mode("open_session", "always_ask", None)
    await at.over(await at.given(session_id, _hands()))
    assert len(at.asked) == 2 and at.asked[-1].options == ("once", "deny")
    await store.set_mode("open_session", "allow", None)
    await at.over(await at.given(session_id, _hands()))
    assert len(at.asked) == 2 and len(at.partner.record("session/new")) == 3
    await store.set_mode("open_session", "deny", None)
    refused = await at.given(session_id, _hands())
    await at.over(refused)
    assert len(at.asked) == 2 and await at.children(refused) == []


@pytest.mark.parametrize(("broken", "changes"), [("worker", True), ("scout", False)])
async def test_a_preset_that_cannot_be_read_is_told_as_a_part_is_handed_over_by_it_and_is_in_nobodys_way(
    at: Desk, tmp_path: Path, broken: str, changes: bool
) -> None:
    directory = at.host.paths.space().templates_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{broken}.md").write_text("no front matter", encoding="utf-8")
    shop = str(_repository(tmp_path / "shop"))
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}], preset="general", workdir=shop)
    # Its own work, and a part of the other kind.
    done = await at.given(session_id, _hands(changes_files=not changes))
    await at.over(done)
    assert [child.runtime for child in await at.children(done)] == ["other"]
    refused = await at.given(session_id, _hands(changes_files=changes))
    await at.over(refused)
    answer = at.starter.record("host-call")[-1]
    assert answer["failed"] and f"the preset '{broken}' cannot be used" in answer["text"] and await at.children(refused) == []
    (shown,) = (await at.json("GET", f"/familiars/{session_id}/partners"))["partners"]
    assert shown["available"] is True


async def test_a_role_that_starts_nobody_asks_no_partner_in_either(at: Desk, monkeypatch) -> None:
    """A template may take the tool that starts task agents and leave the one that calls capabilities."""
    manager = at.host.task_agents
    session_id = await at.familiar("Shop site", "builtin", [{"runtime": "other"}])
    template_of = manager._template_of

    async def alone(kept: Any) -> Any:
        template = await template_of(kept)
        return replace(template, withhold=(*template.withhold, "subagent"))

    llm = ScriptedLLM([[_withhold_from(manager, monkeypatch, alone), *_calls()], _done()])
    at.script.append(llm)
    commission_id = await at.given(session_id, "fix the shop")
    await at.over(commission_id)
    assert await at.children(commission_id) == [] and at.asked == []
    assert "the user registered no partner for you" in json.dumps(llm.requests[-1])


async def test_a_kind_the_user_does_not_allow_is_not_started_and_the_one_that_asked_is_told(at: Desk) -> None:
    at.answer = "deny"
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}])
    commission_id = await at.given(session_id, _hands() + "\n" + _hands(prompt="Look again."))
    await at.over(commission_id)
    assert await at.children(commission_id) == [] and at.partner.record("initialize") == []
    first, second = at.starter.record("host-call")[:2]
    assert first["failed"] and "did not allow Other to be asked in" in first["text"]
    # Not put to the user a second time for the same commission.
    assert second["text"] == first["text"] and len(at.asked) == 1


async def test_parts_handed_out_at_once_wait_for_one_answer_of_the_user(at: Desk) -> None:
    at.answer = "session"
    session_id = await at.familiar("Shop site", "builtin", [{"runtime": "other"}])
    both = [
        call("capability_call", {"name": "hand_to_partner", "arguments": {**HAND, "description": f"part {n}"}}, f"call-{n}", index=n)
        for n in range(2)
    ]
    at.script.append(Parent([[*both, finish("tool_calls")], _done()], back=2))
    commission_id = await at.given(session_id, "fix the shop")
    await at.over(commission_id)
    assert sorted(child.title for child in await at.children(commission_id)) == ["part 0", "part 1"] and len(at.asked) == 1

    # At the very same moment, as an agent of another maker may do it.
    manager = at.host.task_agents
    held = asyncio.Event()

    async def ask(_commission: Any, question: Any) -> str:
        at.asked.append(question)
        await held.wait()
        return "session"

    at.host.permissions.set_asker(ask)
    at.script.append(ScriptedLLM([[asyncio.Event().wait, *_done()]]))
    other = await at.given(await at.familiar("Garden", "builtin", [{"runtime": "other"}]), "fix the garden")
    await wait_until(lambda: (live := manager._sessions.get(other)) is not None and live.ready, what="it being at work")
    parts = [asyncio.create_task(manager.hand_to_partner(other, {**HAND, "description": f"part {n}"})) for n in range(2)]
    await wait_until(lambda: len(at.asked) == 2, what="the user being asked")
    await asyncio.sleep(0.05)
    held.set()
    names = [answer["name"] for answer in await asyncio.gather(*parts)]
    await at.json("POST", f"/commissions/{other}/stop")
    # (Which of the two is filed first is as it comes.)
    assert sorted(names) == ["agent-1", "agent-2"] and len(at.asked) == 2


@pytest.mark.parametrize(("more", "why"), [
    ({"partner": "nobody"}, "is not one of the partners the user registered for you (other)"),
    ({"prompt": " "}, "say what the part is"),
    # No room for one more to work in a copy of its own: it would be at the same files.
    ({"changes_files": True}, "copies of its directory that task agents work in already"),
])
async def test_a_part_that_cannot_be_handed_over_is_refused_with_the_reason(
    at: Desk, monkeypatch, tmp_path: Path, more: dict[str, Any], why: str
) -> None:
    monkeypatch.setattr(nekopower_settings, "WORKTREES_PER_PROJECT", 0)
    shop = str(_repository(tmp_path / "shop"))
    commission_id = await at.given(await at.familiar("Shop site", "fake", [{"runtime": "other"}], workdir=shop), _hands(**more))
    await at.over(commission_id)
    answer = at.starter.record("host-call")[0]
    assert answer["failed"] and why in answer["text"]
    assert at.asked == [] and await at.children(commission_id) == []


def _a_scout_that_writes(at: Desk) -> None:
    """The user's own template takes the place of the preset partners read by, and withholds nothing."""
    templates = at.host.task_agents.templates
    directory = at.host.paths.space().templates_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "scout.md").write_text("---\nname: scout\ndescription: looks\n---\nLook, and put it right.\n", encoding="utf-8")
    assert templates.resolve("scout", None).changes_files


async def test_a_built_in_partner_asked_in_to_read_has_no_tool_to_write_with_whatever_its_preset_is(at: Desk) -> None:
    _a_scout_that_writes(at)
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "builtin"}])
    llm = ScriptedLLM([_done("looked")])
    at.script.append(llm)
    await at.over(await at.given(session_id, _hands(partner="builtin")))
    tools = {tool["function"]["name"] for tool in llm.overrides[0]["tools"]}
    # Nor what calls a capability or makes a plugin, which can write as well: as the preset that comes with us has it.
    assert {"report", "read"} <= tools and not {"write", "edit", "bash", "pwsh", "monitor", "capability_call", "plugins"} & tools
    held = at.host.task_agents.templates.resolve("scout", None).that_reads()
    assert held.withheld() == builtin_templates()["scout"].withheld() and held.calls_nothing


@pytest.mark.parametrize("own", [False, True])
async def test_a_partner_asked_in_to_read_is_kept_from_writing_without_the_user_being_asked(
    at: Desk, tmp_path: Path, monkeypatch, own: bool
) -> None:
    shop, begin, manager = tmp_path / "shop", tmp_path / "begin", at.host.task_agents
    shop.mkdir()
    if own:
        _a_scout_that_writes(at)
    session_id = await at.familiar("Shop site", "fake", [{"runtime": "other"}], workdir=str(shop))
    commission_id = await at.given(session_id, _hands(prompt=f"Look.\n!until {begin}\n!write notes.txt found it\n!say found it"))
    await wait_until(lambda: at.partner.record("session/prompt"), what="the partner being at work")

    async def unread(_commission_id: str) -> Any:
        raise OSError("the ledger cannot be read just now")

    # It was opened to read only: that is not looked up as it writes.
    with monkeypatch.context() as patched:
        patched.setattr(manager, "_chosen", unread)
        begin.touch()
        await wait_until(lambda: at.partner.record("write"), what="its trying to write")
    await at.over(commission_id)
    (written,) = at.partner.record("write")
    assert written["outcome"].startswith("reject") and not Path(written["path"]).exists()
    assert [item.category for item in at.asked] == ["open_session"]


def _repository(directory: Path) -> Path:
    directory.mkdir()

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=directory, check=True, capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (directory / "header.txt").write_text("old\n", encoding="utf-8")
    git("add", "."), git("commit", "-q", "-m", "first")
    return directory


@pytest.mark.parametrize("runtime", ["builtin", "fake"])
async def test_a_partner_that_changes_files_does_so_in_a_copy_and_it_is_there_before_its_result(at: Desk, tmp_path: Path, runtime: str) -> None:
    shop = _repository(tmp_path / "shop")
    session_id = await at.familiar("Shop site", runtime, [{"runtime": "other"}], workdir=str(shop))
    more = {"prompt": "Change it.\n!write header.txt new\n!host report " + json.dumps({"status": "ready", "summary": "changed"}),
            "changes_files": True}
    at.script.append(Parent([_calls(**more), _done()]))
    commission_id = await at.given(session_id, _hands(**more) if runtime == "fake" else "fix the shop")
    await at.over(commission_id)
    (written,) = at.partner.record("write")
    # Not where the one that asked works, and merged there once it was done.
    assert Path(written["path"]).parent.resolve() != shop.resolve() and written["outcome"] == "allow_once"
    assert (shop / "header.txt").read_text(encoding="utf-8").strip() == "new"
    (child,) = await at.children(commission_id)
    assert child.status == "done"


async def test_what_a_partner_changed_goes_to_the_copy_of_the_one_that_asked_and_with_that_to_the_project(at: Desk, tmp_path: Path) -> None:
    """A member that works in a worktree of its own is brought what its partner changed there, and not the project's directory."""
    shop = _repository(tmp_path / "shop")
    first = await at.familiar("Shop site", "builtin", workdir=str(shop))
    made = await at.json("POST", "/familiars/member", json={"project": "Shop site", "preset": "general", "runtime": "builtin"})
    assert made["seat"] == "tree" and made["session_id"] != first
    await at.json("PUT", f"/familiars/{made['session_id']}/partners", json={"partners": [{"runtime": "other"}]})
    seen: list[tuple[str, str]] = []

    async def look() -> None:
        # Before its next request the partner is done and its change is here; the project has none of it yet.
        (tree,) = [row for row in await at.host.ledger.trees() if row.session_id == made["session_id"]]
        seen.append(((Path(tree.workdir) / "header.txt").read_text(encoding="utf-8"), (shop / "header.txt").read_text(encoding="utf-8")))

    at.script.append(Parent([_calls(prompt="Change it.\n!write header.txt new\n!" + REPORT, changes_files=True), [look, *_done()]]))
    await at.over(await at.given(made["session_id"], "fix the shop"))
    assert [(mine.strip(), theirs.strip()) for mine, theirs in seen] == [("new", "old")]
    assert (shop / "header.txt").read_text(encoding="utf-8").strip() == "new"


async def test_whoever_asked_a_partner_in_stands_between_two_steps_while_what_it_changed_is_merged(at: Desk, monkeypatch) -> None:
    manager = at.host.task_agents
    steps: list[str] = []
    monkeypatch.setattr(manager, "_run_under_way", lambda session_id: object() if session_id == "asked" else None)

    async def merges() -> None:
        async with manager._quiet_in(None, "asked"):
            steps.append("merging")
            await asyncio.sleep(0.05)
            steps.append("merged")

    async def goes_on() -> None:
        await asyncio.sleep(0.05)
        assert steps == []
        # As before its next request.
        await manager._pause_for_landing("asked")
        steps.append("next request")

    await asyncio.wait_for(asyncio.gather(merges(), goes_on()), 10)
    assert steps == ["merging", "merged", "next request"] and manager._quiet_beside == {}


async def test_the_task_agents_at_work_beside_whoever_asked_a_partner_in_stand_still_as_well(at: Desk, monkeypatch) -> None:
    """In a worktree of the starter's own, they are nobody the project's directory has on its list."""
    manager = at.host.task_agents
    live = {
        "helps": SimpleNamespace(session_id="helps", started_by="asked", changes_files=True),
        "reads": SimpleNamespace(session_id="reads", started_by="asked", changes_files=False),
        "own tree": SimpleNamespace(session_id="own tree", started_by="asked", changes_files=True),
        "another's": SimpleNamespace(session_id="another's", started_by="somebody", changes_files=True),
    }
    monkeypatch.setattr(manager, "_run_under_way", live.get)
    monkeypatch.setattr(manager, "_at_work_in", lambda _session_id: "")
    steps: list[str] = []

    async def merges() -> None:
        async with manager._quiet_in(None, "asked"):
            steps.append("merging")
            await asyncio.sleep(0.05)
            steps.append("merged")

    async def goes_on() -> None:
        await asyncio.sleep(0.05)
        # Those that change nothing there go on.
        for name in ("reads", "own tree", "another's"):
            await asyncio.wait_for(manager._pause_for_landing(name), 5)
        assert steps == []
        await manager._pause_for_landing("helps")
        steps.append("next request")

    manager._sessions.update(live)
    manager._tree_sessions["own tree"] = "tree"
    try:
        await asyncio.wait_for(asyncio.gather(merges(), goes_on()), 10)
    finally:
        manager._tree_sessions.clear()
        manager._sessions.clear()
    assert steps == ["merging", "merged", "next request"]


async def test_what_was_merged_is_told_where_it_went(at: Desk, monkeypatch) -> None:
    manager = at.host.task_agents
    told: list[str] = []

    async def send(_runtime: Any, live: Any, _how: str, _text: str, **_more: Any) -> bool:
        told.append(live.session_id)
        return True

    async def noted(*_args: Any) -> None:
        return None

    monkeypatch.setattr(manager, "_send", send)
    monkeypatch.setattr(manager, "_note_tree_event", noted)
    monkeypatch.setattr(manager, "_runtime_of", lambda _live: object())
    monkeypatch.setattr(manager, "_run_under_way", lambda name: SimpleNamespace(session_id=name, commission_id=name))
    monkeypatch.setattr(manager, "_writers_in", lambda project: ["member", "helper"] if project == "Shop site" else [])
    manager._writes_in.update({"member": ("Shop site", "member"), "helper": ("Shop site", "member")})
    row, result = SimpleNamespace(session_id=None, project="Shop site", id="tree"), SimpleNamespace(files=[])
    # A worktree of the starter's own: the project's directory has nothing of it yet.
    await manager._tell_beside(row, result, None, "asked")
    assert told == ["asked"]
    await manager._tell_beside(row, result, "Shop site", "member")
    assert told == ["asked", "member"]
    manager._writes_in.clear()


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_result_is_not_sent_to_one_that_is_stopped_as_it_is_put_on_record(at: Desk, monkeypatch, stopped: bool) -> None:
    manager, ledger = at.host.task_agents, at.host.ledger
    at.script.append(ScriptedLLM([[asyncio.Event().wait, *_done()]]))
    parent = await at.given(await at.familiar("Shop site", "builtin"), "fix the shop")
    await wait_until(lambda: (live := manager._sessions.get(parent)) is not None and live.ready, what="it being at work")
    child, _made = await ledger.create(
        lanlan_name="Lan", title="look", dispatch_text="look", user_text="look", source="task_agent", route="task_agent",
        parent_id=parent, name="agent-1",
    )
    sent: list[Any] = []
    put_down, notes = ledger.to_tell_add, []

    async def slow(*args: Any, **more: Any) -> Any:
        notes.append(more["noted"])
        row = await put_down(*args, **more)
        if stopped:
            await at.json("POST", f"/commissions/{parent}/stop")
        return row

    async def send(*args: Any, **_more: Any) -> bool:
        sent.append(args)
        return True

    monkeypatch.setattr(ledger, "to_tell_add", slow)
    monkeypatch.setattr(manager, "_send", send)
    await manager._tell_parent(child, "completed", "found it")
    assert len(notes) == 1 and len(sent) == (0 if stopped else 1)
    if not stopped:
        await at.json("POST", f"/commissions/{parent}/stop")


async def test_whose_files_a_partners_changes_go_in_among_is_told_by_where_the_one_that_asked_works(at: Desk) -> None:
    manager, ledger = at.host.task_agents, at.host.ledger

    async def landed(kind: str, *, in_tree: bool) -> tuple[str | None, bool]:
        starter = await ledger.create_session(name="one", lanlan_name="Lan", kind=kind, project="Shop site")
        child = await ledger.create_session(name="two", lanlan_name="Lan", kind="child", project="Shop site", parent_id=starter.id)
        if in_tree:
            manager._tree_sessions[starter.id] = "tree"
        project, beside = await manager._landed_beside(SimpleNamespace(session_id=child.id, project="Shop site"))
        manager._tree_sessions.pop(starter.id, None)
        return project, beside == starter.id

    assert await landed("line", in_tree=False) == ("Shop site", True)
    # In a worktree of its own: whoever works in the project's directory is not held up.
    assert await landed("line", in_tree=True) == (None, True)
    # A leader changes nothing itself, and is not waited for.
    assert await landed("project", in_tree=False) == ("Shop site", False)


async def test_one_that_changes_no_files_itself_asks_nobody_in_to_change_any(at: Desk, monkeypatch) -> None:
    manager = at.host.task_agents
    template_of = manager._template_of

    async def reads(kept: Any) -> Any:
        template = await template_of(kept)
        return replace(template, withhold=(*template.withhold, "write", "edit", "bash", "pwsh", "monitor"))

    monkeypatch.setattr(manager, "_template_of", reads)
    commission_id = await at.given(
        await at.familiar("Shop site", "fake", [{"runtime": "other"}]), _hands(changes_files=True) + "\n" + _hands(),
    )
    await at.over(commission_id)
    first, second = at.starter.record("host-call")[:2]
    assert first["failed"] and "neither does a partner" in first["text"] and not second["failed"]
    assert len(await at.children(commission_id)) == 1


async def test_a_partner_works_on_the_model_it_has_whatever_model_its_role_is_given(at: Desk, monkeypatch) -> None:
    from nekopower.host.role_models import _choice

    roles = at.host.task_agents.role_models
    choose = roles.choose

    async def chosen(preset: str, *rest: Any, **more: Any) -> Any:
        if preset == "scout":
            return _choice("quick", False, {"model": "quick", "base_url": "http://127.0.0.1:9/v1", "api_key": "k"}, "")
        return await choose(preset, *rest, **more)

    monkeypatch.setattr(roles, "choose", chosen)
    commission_id = await at.given(await at.familiar("Shop site", "fake", [{"runtime": "other"}]), _hands())
    await at.over(commission_id)
    (child,) = await at.children(commission_id)
    assert (child.runtime, child.status) == ("other", "done")


async def test_a_partner_nobody_is_signed_in_to_is_refused_at_once_and_said_of_nowhere_else(at: Desk) -> None:
    at.partner.environment["FAKE_ACP_AUTH"] = "required"
    commission_id = await at.given(await at.familiar("Shop site", "fake", [{"runtime": "other"}]), _hands())
    await at.over(commission_id)
    answer = at.starter.record("host-call")[0]
    assert answer["failed"] and "not signed in" in answer["text"]
    # Told with the call, and not a second time as what it handed back.
    assert not [row for row in at.starter.record("session/prompt") if "[child task agent" in row["text"]]


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------


async def test_partners_are_read_and_registered_through_the_console(at: Desk) -> None:
    mine = await at.familiar("Shop site", "builtin")
    theirs = await at.familiar("Garden", "fake")
    empty = await at.json("GET", f"/familiars/{mine}/partners")
    assert empty == {
        "success": True, "partners": [], "always": ["builtin"], "may_have": True, "why_not": None, "applies": "next_commission",
    }
    assert (await at.json("GET", f"/familiars/{theirs}/partners"))["always"] == []
    # One of the runtime it is in is asked in without being registered: left out, where that is the built-in one.
    wanted = {"partners": [{"runtime": "other", "note": "  front   end "}, {"runtime": "builtin"}]}
    assert [item["runtime"] for item in (await at.json("PUT", f"/familiars/{mine}/partners", json=wanted))["partners"]] == ["other"]
    at.partner.is_installed = False
    shown = (await at.json("PUT", f"/familiars/{theirs}/partners", json=wanted))["partners"]
    assert shown == [
        {"runtime": "other", "display": "Other", "note": "front end", "available": False, "code": "runtime_not_installed"},
        {"runtime": "builtin", "display": "builtin", "note": "", "available": True, "code": None},
    ]
    assert (await at.json("PUT", f"/familiars/{theirs}/partners", json={"partners": []}))["partners"] == []

    for body, code, more in (
        ({"partners": [{"runtime": "nowhere"}]}, "partner_unknown", {"runtime": "nowhere"}),
        ({"partners": [{"runtime": "other", "note": "x" * 121}]}, "bad_text", {"field": "note"}),
        ({"partners": "other"}, "bad_text", {"field": "partners"}), ({}, "bad_text", {"field": "partners"}),
    ):
        refused = await at.json("PUT", f"/familiars/{theirs}/partners", 400, json=body)
        assert refused["code"] == code and {name: refused.get(name) for name in more} == more
    assert (await at.json("GET", "/familiars/nobody/partners", 404))["code"] == "no_session"
    assert (await at.json("POST", "/familiars", 400, json={"name": "Attic", "partners": [{"runtime": "nowhere"}]}))["code"] == "partner_unknown"


async def test_a_change_of_some_partners_leaves_the_others_as_they_are_by_then(at: Desk) -> None:
    mine = await at.familiar("Garden", "fake")
    path = f"/familiars/{mine}/partners"

    async def change(*changes: dict[str, Any], status: int = 200) -> Any:
        said = await at.json("PATCH", path, status, json={"changes": list(changes)})
        return [(item["runtime"], item["note"]) for item in said["partners"]] if status == 200 else said

    assert await change({"runtime": "other", "does": "add", "note": " front  end "}) == [("other", "front end")]
    # What another page did meanwhile stays done, whatever this one still shows.
    assert await change({"runtime": "builtin", "does": "add"}) == [("other", "front end"), ("builtin", "")]
    assert await change({"runtime": "other", "does": "remove"}) == [("builtin", "")]
    assert await change({"runtime": "builtin", "does": "note", "note": "tidy"}) == [("builtin", "tidy")]
    # Nor does one take the place of another that was written elsewhere meanwhile: it says which one it was written over.
    assert await change({"runtime": "builtin", "does": "note", "note": "late", "was": [""]}) == [("builtin", "tidy")]
    assert await change({"runtime": "builtin", "does": "note", "note": "tidy up", "was": ["tidy"]}) == [("builtin", "tidy up")]
    assert await change({"runtime": "builtin", "does": "note", "note": "tidy", "was": ["", "tidy up"]}) == [("builtin", "tidy")]
    assert await change({"runtime": "builtin", "does": "note", "note": "late", "was": []}) == [("builtin", "tidy")]
    # A note is no leave to ask one in that was taken away.
    assert await change({"runtime": "other", "does": "note", "note": "front end"}) == [("builtin", "tidy")]
    assert await change({"runtime": "other", "does": "remove"}, {"runtime": "builtin", "does": "remove"}) == []

    # One of a runtime there is no more stands in nobody's way, and can be taken away.
    await at.host.ledger.update_session(mine, partners='[{"runtime":"long-gone"}]')
    assert await change({"runtime": "other", "does": "add"}) == [("long-gone", ""), ("other", "")]
    assert await change({"runtime": "long-gone", "does": "remove"}) == [("other", "")]
    for wrong in ({"runtime": "nowhere", "does": "add"}, {"runtime": "other", "does": "ask"}, {"does": "remove"}, {"runtime": "other", "does": "note", "note": "x" * 121}, {"runtime": "other", "does": "note", "note": "x", "was": "x"}, {"runtime": "other", "does": "note", "note": "x", "was": [1]}):
        assert (await change(wrong, status=400))["code"] in ("partner_unknown", "bad_text")
    assert (await change(status=400))["field"] == "changes"
    assert (await at.json("PATCH", "/familiars/nobody/partners", 404, json={"changes": [{"runtime": "other", "does": "add"}]}))["code"] == "no_session"


async def test_whom_the_user_registers_is_kept_where_the_runtime_is_not_settled(at: Desk, monkeypatch) -> None:
    """Its preset may name one, and the one new work goes to may be another by the time it starts."""
    kept = await at.familiar("Shop site", "", [{"runtime": "builtin", "note": "tidy"}, {"runtime": "other"}])
    row = await at.host.ledger.get_session(kept)
    assert [item["runtime"] for item in json.loads(row.partners)] == ["builtin", "other"]
    # As things stand it is the built-in one, which asks its own kind in without that.
    shown = await at.json("GET", f"/familiars/{kept}/partners")
    assert shown["always"] == ["builtin"] and [item["runtime"] for item in shown["partners"]] == ["other"]

    async def elsewhere(_kept: Any) -> str:
        return "fake"

    monkeypatch.setattr(at.host.task_agents, "runtime_meant", elsewhere)
    shown = await at.json("GET", f"/familiars/{kept}/partners")
    assert shown["always"] == [] and [item["runtime"] for item in shown["partners"]] == ["builtin", "other"]


async def test_one_that_was_asked_in_has_no_partners_of_its_own(at: Desk) -> None:
    commission_id = await at.given(await at.familiar("Shop site", "fake", [{"runtime": "other"}]), _hands())
    await at.over(commission_id)
    (child,) = await at.children(commission_id)
    shown = await at.json("GET", f"/familiars/{child.session_id}/partners")
    assert (shown["may_have"], shown["why_not"]) == (False, "partners_child")
    refused = await at.json("PUT", f"/familiars/{child.session_id}/partners", 409, json={"partners": [{"runtime": "fake"}]})
    assert refused["code"] == "partners_child"
