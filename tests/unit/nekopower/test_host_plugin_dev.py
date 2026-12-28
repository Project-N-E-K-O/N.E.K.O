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

"""The plugins a project of task agents writes in the plugin workbench (``nekopower.host.plugin_dev``)."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.host.permissions import (
    DENIED_BY_SETTINGS,
    DENIED_BY_USER,
    PLUGIN_DEPENDENCIES,
    PLUGIN_RUN,
    PermissionGate,
    PermissionStore,
)
from nekopower.host.plugin_dev import DEPENDENCIES_PENDING, PluginDesk, Workbench, WorkbenchError

from tests.support import loop_waits
from tests.support.cut_off_work import until_cut_off

pytestmark = pytest.mark.unit


class FakeWorkbench:
    """The workbench routes, in memory: records as ``GET /plugin-projects`` lists them."""

    def __init__(self, folders: dict[str, Path] | None = None) -> None:
        # The folder of each project of the task agent space, for the binding to be told.
        self.folders = folders or {}
        self.records: list[dict[str, Any]] = []
        self.calls: list[tuple[str, ...]] = []
        self.pending: set[str] = set()
        self.plan_state = "awaiting_confirmation"

    def add(self, plugin_id: str, source_dir: Path, owner: str | None = None, *, running: bool = False) -> dict[str, Any]:
        record = {
            "project_id": f"p-{plugin_id}", "plugin_id": plugin_id, "name": plugin_id, "source_dir": str(source_dir),
            "status": "ok", "running": running, "loaded": running, "familiar_project": None,
            "in_development": False, "binding": None, "familiar_workdir": None,
        }
        self.records.append(record)
        self._bind(record, owner)
        return record

    def _bind(self, record: dict[str, Any], owner: str | None, workdir: str | None = None) -> None:
        record["familiar_project"] = owner
        if owner is None:
            record["binding"] = record["familiar_workdir"] = None
            return
        # Judged against the directory the familiar project said it has (``familiar_workdir``).
        folder = Path(workdir) if workdir else self.folders.get(owner)
        record["familiar_workdir"] = str(folder) if folder else None
        source = Path(record["source_dir"])
        record["binding"] = "valid" if folder is not None and folder in (source, source.parent) else "invalid"

    def _by_project(self, project_id: str) -> dict[str, Any]:
        return next(item for item in self.records if item["project_id"] == project_id)

    async def projects(self) -> list[dict[str, Any]]:
        self.calls.append(("list",))
        return [dict(item) for item in self.records]

    async def create(self, parent_dir: str, plugin_id: str, name: str, description: str, **familiar: Any) -> dict[str, Any]:
        self.calls.append(("create", parent_dir, plugin_id))
        self.created_with = familiar
        record = self.add(plugin_id, Path(parent_dir) / plugin_id)
        self._bind(record, familiar.get("familiar_project"), familiar.get("familiar_workdir"))
        record["in_development"] = bool(familiar.get("in_development"))
        return {"project_id": record["project_id"], "project_dir": record["source_dir"]}

    async def set_familiar_project(self, project_id: str, project: str | None, workdir: str | None = None) -> dict[str, Any]:
        self.calls.append(("bind", project_id, str(project), str(workdir)))
        record = self._by_project(project_id)
        self._bind(record, project, workdir)
        return dict(record)

    async def set_in_development(self, project_id: str, on: bool) -> dict[str, Any]:
        self.calls.append(("dev", project_id, str(on)))
        record = self._by_project(project_id)
        record["in_development"] = on
        return dict(record)

    async def precheck(self, project_id: str) -> Any:
        self.calls.append(("precheck", project_id))
        return {"ok": True, "gates": []}

    async def reload(self, plugin_id: str) -> Any:
        self.calls.append(("reload", plugin_id))
        if plugin_id in self.pending:
            raise WorkbenchError("dependencies pending", code=DEPENDENCIES_PENDING, status=409)
        next(item for item in self.records if item["plugin_id"] == plugin_id)["running"] = True
        return {"success": True}

    async def stop(self, plugin_id: str) -> Any:
        self.calls.append(("stop", plugin_id))
        return {}

    async def undecided_permissions(self, plugin_id: str, **_: Any) -> list[dict[str, Any]]:
        return list(getattr(self, "undecided", {}).get(plugin_id, []))

    async def dependencies(self, plugin_id: str, **_: Any) -> dict[str, Any]:
        return {"plugin_id": plugin_id, "state": None, "pending": plugin_id in self.pending}

    async def install_dependencies(self, plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        self.calls.append(("deps", plugin_id, str(confirm_lock_sha256)))
        if confirm_lock_sha256 is None:
            return {
                "plugin_id": plugin_id, "state": self.plan_state, "pending": True, "lock_sha256": "abc",
                "packages": [{"name": "requests", "version": "2.32.3", "size": 1}],
            }
        self.pending.discard(plugin_id)
        return {"plugin_id": plugin_id, "state": "completed", "pending": False}


class Asker:
    def __init__(self, answer: str = "once") -> None:
        self.answer = answer
        self.asked: list[Any] = []

    async def __call__(self, commission_id: str, ask: Any) -> str:
        self.asked.append(ask)
        return self.answer


def _commission(cid: str = "c1") -> Any:
    return types.SimpleNamespace(id=cid, lanlan_name="Lan", conversation_id=None, user_text="", lang="en")


@pytest.fixture
def setup(tmp_path: Path) -> Any:
    mine, theirs = tmp_path / "plugin_dev" / "Weather", tmp_path / "plugin_dev" / "Mail"
    mine.mkdir(parents=True)
    theirs.mkdir(parents=True)
    bench = FakeWorkbench({"Weather": mine, "Mail": theirs})
    store = PermissionStore(tmp_path / "permissions.json")
    asker = Asker()
    gate = PermissionGate(store, asker)
    desk = PluginDesk(bench, permissions=gate, ledger=None, sleep=_no_sleep)
    return types.SimpleNamespace(bench=bench, store=store, asker=asker, gate=gate, desk=desk, mine=mine, theirs=theirs)


async def _no_sleep(seconds: float) -> None:
    del seconds


async def _do(setup: Any, tool: str, project: str = "Weather", **arguments: Any) -> str:
    folder = setup.mine if project == "Weather" else setup.theirs
    return await setup.desk.carry_out(_commission(), tool, arguments, project=project, workdir=str(folder))


# -- the project's boundary ----------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("plugin_run", {}),
        ("plugin_try", {"entry": "run"}),
        ("plugin_dev_mode", {"on": False}),
        ("plugin_check", {}),
    ],
)
async def test_a_plugin_of_another_project_is_not_run_tried_or_switched_from_here(setup, tool, arguments):
    setup.bench.add("mailer", setup.theirs / "mailer", "Mail", running=True)
    with pytest.raises(RuntimeError, match="belongs to another project"):
        await _do(setup, tool, plugin_id="mailer", **arguments)
    # Refused before anything of it was asked or touched.
    assert setup.asker.asked == []
    assert [call[0] for call in setup.bench.calls] == ["list"]


async def test_a_plugin_no_project_has_or_whose_binding_is_broken_is_refused(setup, tmp_path):
    setup.bench.add("loose", tmp_path / "elsewhere" / "loose")
    with pytest.raises(RuntimeError, match="not bound to this project"):
        await _do(setup, "plugin_run", plugin_id="loose")
    # Named this project's, but its folder is two levels down: the binding does not hold.
    setup.bench.add("deep", setup.mine / "sub" / "deep", "Weather")
    with pytest.raises(RuntimeError, match="binding of the plugin 'deep' is broken"):
        await _do(setup, "plugin_run", plugin_id="deep")
    assert setup.asker.asked == []


async def test_the_list_names_only_the_project_s_own_plugins(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.add("mailer", setup.theirs / "mailer", "Mail")
    listed = await _do(setup, "plugin_list")
    assert "weather_now" in listed and "mailer" not in listed


# -- making and taking a plugin --------------------------------------------------


async def test_a_plugin_is_made_in_the_project_s_folder_bound_to_it_with_development_mode_on(setup):
    said = await _do(setup, "plugin_create", plugin_id="weather_now", name="Weather now", description="d")
    assert ("create", str(setup.mine), "weather_now") in setup.bench.calls
    (record,) = setup.bench.records
    assert (record["familiar_project"], record["in_development"], record["binding"]) == ("Weather", True, "valid")
    # Made and bound in the one request, with the project's directory.
    assert setup.bench.created_with == {
        "familiar_project": "Weather", "familiar_workdir": str(setup.mine), "in_development": True,
    }
    assert not any(call[0] in ("bind", "dev") for call in setup.bench.calls)
    # The guides of the scaffold are the ones it is told to read.
    # Said as paths of the system it runs on (backslashes on Windows).
    assert "AGENTS.md" in said and str(Path(".agents", "skills", "neko-plugin", "SKILL.md")) in said


async def test_no_plugin_is_made_in_the_host_s_own_folder(setup, tmp_path, monkeypatch):
    from nekopower.host import paths

    monkeypatch.setattr(paths, "data_root", lambda: tmp_path)
    inside = tmp_path / "nekopower" / "task_agents" / "projects" / "Weather" / "work"
    inside.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="among the host's own files"):
        await setup.desk.carry_out(
            _commission(), "plugin_create", {"plugin_id": "x", "name": "x"}, project="Weather", workdir=str(inside)
        )
    assert setup.bench.records == []


async def test_a_plugin_is_adopted_where_its_folder_is_the_project_s_and_not_from_another_project(setup, tmp_path):
    setup.bench.add("weather_old", setup.mine / "weather_old")
    assert "is this project's now" in await _do(setup, "plugin_adopt", plugin_id="weather_old")
    assert setup.bench.records[0]["familiar_project"] == "Weather"
    # One elsewhere is left as it was: its binding would not hold.
    setup.bench.add("far", tmp_path / "far" / "far")
    with pytest.raises(RuntimeError, match="not this project's folder"):
        await _do(setup, "plugin_adopt", plugin_id="far")
    assert setup.bench.records[1]["familiar_project"] is None
    # And none is taken from another project.
    setup.bench.add("mailer", setup.theirs / "mailer", "Mail")
    with pytest.raises(RuntimeError, match="belongs to another project"):
        await _do(setup, "plugin_adopt", plugin_id="mailer")
    assert setup.bench.records[2]["familiar_project"] == "Mail"


# -- starting it: the permission ---------------------------------------------------


async def test_starting_a_plugin_is_asked_first_by_default_and_once_allowed_for_the_session_not_again(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    assert await setup.store.mode(PLUGIN_RUN) == "first_ask"
    setup.asker.answer = "session"
    await _do(setup, "plugin_run", plugin_id="weather_now")
    (ask,) = setup.asker.asked
    assert (ask.category, ask.options, ask.detail["title"]) == (PLUGIN_RUN, ("always", "session", "once", "deny"), "weather_now")
    await _do(setup, "plugin_run", plugin_id="weather_now")
    assert len(setup.asker.asked) == 1
    assert [call for call in setup.bench.calls if call[0] == "reload"] == [("reload", "weather_now")] * 2


@pytest.mark.parametrize(
    ("mode", "answer", "asked", "options", "started"),
    [
        ("allow", "deny", 0, None, True),
        ("deny", "once", 0, None, False),
        ("always_ask", "once", 1, ("once", "deny"), True),
        ("first_ask", "deny", 1, ("always", "session", "once", "deny"), False),
        ("auto", "once", 1, ("always", "session", "once", "deny"), True),
    ],
)
async def test_the_five_modes_hold_for_starting_a_plugin_as_for_any_category(setup, mode, answer, asked, options, started):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    assert await setup.store.set_mode(PLUGIN_RUN, mode)
    setup.asker.answer = answer
    if started:
        await _do(setup, "plugin_run", plugin_id="weather_now")
    else:
        reason = DENIED_BY_SETTINGS if mode == "deny" else DENIED_BY_USER
        with pytest.raises(RuntimeError, match=reason):
            await _do(setup, "plugin_run", plugin_id="weather_now")
    assert len(setup.asker.asked) == asked
    if options is not None:
        assert setup.asker.asked[0].options == options
    assert (("reload", "weather_now") in setup.bench.calls) is started


async def test_always_makes_it_allowed_in_the_settings(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.asker.answer = "always"
    await _do(setup, "plugin_run", plugin_id="weather_now")
    assert await setup.store.mode(PLUGIN_RUN) == "allow"


# -- its locked Python packages ----------------------------------------------------


async def test_locked_packages_are_listed_to_the_user_installed_once_they_agree_and_the_plugin_started(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    said = await _do(setup, "plugin_run", plugin_id="weather_now")
    run, deps = setup.asker.asked
    assert run.category == PLUGIN_RUN
    # Asked every time, with the packages named.
    assert (deps.category, deps.options) == (PLUGIN_DEPENDENCIES, ("once", "deny"))
    assert "requests 2.32.3" in deps.detail["title"]
    assert ("deps", "weather_now", "abc") in setup.bench.calls
    assert [call for call in setup.bench.calls if call[0] == "reload"] == [("reload", "weather_now")] * 2
    assert "is running" in said


async def test_declined_packages_are_not_installed_and_the_plugin_is_not_started(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    answers = iter(["once", "deny"])

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        return next(answers)

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="were not installed"):
        await _do(setup, "plugin_run", plugin_id="weather_now")
    assert not any(call[0] == "deps" and call[2] != "None" for call in setup.bench.calls)


async def test_a_plan_not_ready_within_the_wait_says_to_call_again(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    setup.bench.plan_state = "planning"

    async def planning(plugin_id: str, **_: Any) -> dict[str, Any]:
        return {"plugin_id": plugin_id, "state": "planning", "pending": True}

    setup.bench.dependencies = planning  # type: ignore[method-assign]
    said = await _do(setup, "plugin_run", plugin_id="weather_now")
    assert "call plugin_run again" in said
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN]


async def test_asked_ahead_of_a_call_in_dsh_the_call_asks_nothing_again(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    commission = _commission()
    arguments = {"plugin_id": "weather_now"}
    await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN, PLUGIN_DEPENDENCIES]
    # Nothing was started or installed ahead.
    assert not any(call[0] == "reload" or (call[0] == "deps" and call[2] != "None") for call in setup.bench.calls)
    await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine))
    assert len(setup.asker.asked) == 2
    assert ("deps", "weather_now", "abc") in setup.bench.calls


# -- the HTTP client ---------------------------------------------------------------


async def test_the_workbench_is_reached_on_its_routes_and_a_refusal_is_read_by_its_code():
    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        # The native caller the mutation guard lets through: no Origin, no Referer.
        assert "origin" not in request.headers and "referer" not in request.headers
        if request.url.path.endswith("/reload"):
            return httpx.Response(409, json={"detail": "pending"}, headers={"X-Error-Code": DEPENDENCIES_PENDING})
        return httpx.Response(200, json=[] if request.method == "GET" else {"ok": True})

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    bench = Workbench(base_url="http://127.0.0.1:1", client_factory=factory)
    assert await bench.projects() == []
    await bench.set_familiar_project("p1", "Weather", "/data/plugin_dev/Weather")
    await bench.set_in_development("p1", True)
    with pytest.raises(WorkbenchError) as refused:
        await bench.reload("weather_now")
    assert refused.value.code == DEPENDENCIES_PENDING
    assert seen == [
        ("GET", "/plugin-projects", None),
        ("PUT", "/plugin-projects/p1/familiar-project", {"familiar_project": "Weather", "familiar_workdir": "/data/plugin_dev/Weather"}),
        ("PUT", "/plugin-projects/p1/in-development", {"in_development": True}),
        ("POST", "/plugin/weather_now/reload", None),
    ]


# -- through a session: a project for plugins, a plugin made in it, started once allowed ----


from tests.unit.nekopower.host_fakes import let_go, wait_status, wait_until  # noqa: E402
from tests.unit.nekopower.test_host_staff import _more, _report, _tool_results, hosts  # noqa: E402,F401
from tests.unit.nekopower.test_host_role_models import _host  # noqa: E402


async def test_a_loose_task_agent_makes_a_project_under_plugin_dev_and_a_plugin_in_it_and_starts_it(hosts, tmp_path, monkeypatch):
    from nekopower.host import plugin_dev
    from tests.unit.nekopower.fakes import ScriptedLLM

    root = tmp_path / "data" / "plugin_dev"
    monkeypatch.setattr(plugin_dev, "plugin_dev_root", lambda: root)
    llm = ScriptedLLM([
        _more("project", name="Weather", description="A plugin for the weather", plugin="new"),
        _more("plugin_create", plugin_id="weather_now", name="Weather now", description="Today's weather"),
        _more("plugin_run", plugin_id="weather_now"),
        _report("plugin written and running"),
    ])
    host = _host(hosts, tmp_path, lambda spec: llm, None)
    bench = FakeWorkbench({"Weather": root / "Weather"})
    host.task_agents.plugin_desk.workbench = bench
    receipt = await host.dispatch("I need a plugin that tells the weather", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    # Making the project is put to the user, as any project a task agent proposes.
    question = (await wait_status(host, receipt.commission_id, "waiting_user")).question()
    assert question["category"] == "staffing"
    assert await host.answer(receipt.commission_id, "yes", choice="once")
    # Starting the plugin it made is asked first.
    async def asked_to_start() -> bool:
        now = await host.ledger.get(receipt.commission_id)
        return now.status == "waiting_user" and (now.question() or {}).get("category") == PLUGIN_RUN

    await wait_until(asked_to_start, what="the question about starting the plugin")
    question = (await host.ledger.get(receipt.commission_id)).question()
    assert (question["category"], question["detail"]["title"]) == (PLUGIN_RUN, "weather_now")
    assert await host.answer(receipt.commission_id, "yes", choice="once")
    done = await wait_status(host, receipt.commission_id, "done")
    await let_go(host)

    (project,) = await host.space.list_projects()
    # The project's folder is under plugin_dev; the task agent's own working directory was not changed.
    assert (project.name, Path(project.workdir)) == ("Weather", root / "Weather")
    assert (root / "Weather").is_dir()
    session = await host.ledger.get_session(done.session_id)
    assert Path(session.workdir) != root / "Weather"
    assert ("create", str(root / "Weather"), "weather_now") in bench.calls
    (record,) = bench.records
    assert (record["familiar_project"], record["in_development"], record["binding"]) == ("Weather", True, "valid")
    assert ("reload", "weather_now") in bench.calls
    assert "is running" in _tool_results(llm.requests[-1])


async def test_a_task_agent_of_no_project_is_told_to_make_one_first(hosts, tmp_path):
    from tests.unit.nekopower.fakes import ScriptedLLM

    llm = ScriptedLLM([_more("plugin_list"), _report("told")])
    host = _host(hosts, tmp_path, lambda spec: llm, None)
    host.task_agents.plugin_desk.workbench = bench = FakeWorkbench()
    receipt = await host.dispatch("list my plugins", lanlan_name="Lan", lang="en")
    await host.brain.settle()
    await wait_status(host, receipt.commission_id, "done")
    await let_go(host)
    assert 'staff tool project and plugin "new"' in _tool_results(llm.requests[-1])
    assert bench.calls == []


async def test_archiving_a_project_that_writes_plugins_leaves_its_plugins_as_they_are(hosts, tmp_path):
    host = _host(hosts, tmp_path, lambda spec: None, None)
    host.task_agents.plugin_desk.workbench = bench = FakeWorkbench()
    folder = tmp_path / "plugin_dev" / "Weather"
    (folder / "weather_now").mkdir(parents=True)
    (folder / "weather_now" / "plugin.toml").write_text("[plugin]\nid = 'weather_now'\n", encoding="utf-8")
    await host.space.open_project("Weather", description="weather", workdir=str(folder))
    bench.add("weather_now", folder / "weather_now", "Weather")
    before = json.dumps(bench.records, sort_keys=True)

    archived = await host.archive_project("Weather")
    assert archived["name"] == "Weather"
    assert [item.name for item in await host.space.list_projects(include_archived=False)] == []
    # Nothing was asked of the workbench, and the plugin's folder is where it was.
    assert bench.calls == [] and json.dumps(bench.records, sort_keys=True) == before
    assert (folder / "weather_now" / "plugin.toml").is_file()


# -- review: what plan mode locks, how long an answer given ahead holds, trying an entry -------


def test_the_tools_that_make_change_start_or_call_a_plugin_are_locked_in_plan_mode_and_withheld_from_copies():
    from config.nekopower_settings import TASK_AGENT_FORK_WITHHELD_TOOLS
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS
    from nekopower.runtime.permissions import _LOCKED_IN_PLAN_MODE

    assert set(ON_DEMAND_GROUPS["plugins"]["tools"]) - {"plugin_list"} <= _LOCKED_IN_PLAN_MODE
    assert "plugin_list" not in _LOCKED_IN_PLAN_MODE
    assert "plugins" in TASK_AGENT_FORK_WITHHELD_TOOLS


async def test_an_answer_given_ahead_holds_from_the_end_of_the_look_ahead_however_long_planning_took(setup):
    now = [0.0]
    setup.desk._clock = lambda: now[0]
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    planned = setup.bench.install_dependencies

    async def slow(plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        if confirm_lock_sha256 is None:
            now[0] += 45.0  # longer than an answer given ahead is kept
        return await planned(plugin_id, confirm_lock_sha256)

    setup.bench.install_dependencies = slow  # type: ignore[method-assign]
    commission, arguments = _commission(), {"plugin_id": "weather_now"}
    await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    now[0] += 5.0
    await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine))
    # Asked once each, ahead; not again in the call.
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN, PLUGIN_DEPENDENCIES]
    assert ("deps", "weather_now", "abc") in setup.bench.calls
    setup.desk.forget(commission.id)
    assert setup.desk._rulings == {}


async def test_an_entry_of_the_project_s_running_plugin_is_tried_as_the_gateway_calls_one(setup, monkeypatch):
    from nekopower.host import plugin_runs

    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    ran: list[dict[str, Any]] = []

    async def run(ledger: Any, runner: Any, **kwargs: Any) -> Any:
        ran.append(kwargs)
        return types.SimpleNamespace(success=True, data={"text": "sunny"})

    monkeypatch.setattr(plugin_runs, "audited_run_entry", run)
    monkeypatch.setattr(plugin_runs, "describe_result", lambda entry, outcome, lang=None: f"result: {outcome.data['text']}")
    registry = types.SimpleNamespace()

    async def plugins() -> list[dict[str, Any]]:
        return [{"id": "weather_now", "entries": [{"id": "today", "name": "today"}]}]

    registry.plugins = plugins
    setup.desk._registry, setup.desk._runner = registry, object()
    said = await _do(setup, "plugin_try", plugin_id="weather_now", entry="today", arguments={"city": "Kyoto"})
    assert said == "result: sunny"
    assert (ran[0]["plugin_id"], ran[0]["entry_id"], ran[0]["args"]) == ("weather_now", "today", {"city": "Kyoto"})
    # An entry it has not, and a plugin that does not run, are not called.
    with pytest.raises(RuntimeError, match="no entry 'nope'"):
        await _do(setup, "plugin_try", plugin_id="weather_now", entry="nope")
    setup.bench.records[0]["running"] = False
    with pytest.raises(RuntimeError, match="not running"):
        await _do(setup, "plugin_try", plugin_id="weather_now", entry="today")
    assert len(ran) == 1


async def test_one_that_works_elsewhere_is_told_to_hand_the_writing_over_and_one_in_the_folder_is_not(setup, tmp_path):
    elsewhere = await setup.desk.carry_out(
        _commission(), "plugin_create", {"plugin_id": "a_one", "name": "a"}, project="Weather",
        workdir=str(setup.mine), own_workdir=str(tmp_path / "work"),
    )
    assert "staff tool hand" in elsewhere
    inside = await setup.desk.carry_out(
        _commission(), "plugin_create", {"plugin_id": "b_two", "name": "b"}, project="Weather",
        workdir=str(setup.mine), own_workdir=str(setup.mine),
    )
    assert "staff tool hand" not in inside and "AGENTS.md" in inside


# -- review round 1: what runs the plugin's code is asked; dsh asks ahead; settings tightened ----


async def test_a_check_runs_the_plugin_s_tests_so_it_is_asked_as_starting_it_is(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.asker.answer = "deny"
    with pytest.raises(RuntimeError, match="not checked"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert not any(call[0] == "precheck" for call in setup.bench.calls)
    setup.asker.answer = "once"
    assert '"ok": true' in await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [(ask.category, ask.detail["tool"]) for ask in setup.asker.asked] == [(PLUGIN_RUN, "plugin_check")] * 2


async def test_a_check_longer_than_a_call_waits_goes_on_and_the_next_call_takes_it_up(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "CHECK_WAIT_SECONDS", 0.05)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    release = asyncio.Event()

    async def slow(project_id: str) -> Any:
        setup.bench.calls.append(("precheck", project_id))
        await release.wait()
        return {"passed": True}

    setup.bench.precheck = slow  # type: ignore[method-assign]
    assert "still running" in await _do(setup, "plugin_check", plugin_id="weather_now")
    assert "still running" in await _do(setup, "plugin_check", plugin_id="weather_now")
    release.set()
    assert '"passed": true' in await _do(setup, "plugin_check", plugin_id="weather_now")
    # One check, asked about once.
    assert [call for call in setup.bench.calls if call[0] == "precheck"] == [("precheck", "p-weather_now")]
    assert len(setup.asker.asked) == 1


async def test_switching_a_running_plugin_s_development_mode_reloads_it_so_it_is_asked_and_a_stopped_one_is_not(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    setup.bench.records[0]["in_development"] = True
    setup.asker.answer = "deny"
    with pytest.raises(RuntimeError, match="not switched"):
        await _do(setup, "plugin_dev_mode", plugin_id="weather_now", on=False)
    assert setup.bench.records[0]["in_development"] is True
    setup.bench.records[0]["running"] = False
    await _do(setup, "plugin_dev_mode", plugin_id="weather_now", on=False)
    assert setup.bench.records[0]["in_development"] is False
    assert [ask.detail["tool"] for ask in setup.asker.asked] == ["plugin_dev_mode"]


async def test_trying_an_entry_is_asked_ahead_in_dsh_and_the_call_asks_nothing_again(setup, monkeypatch):
    from nekopower.host import plugin_runs

    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    assert await setup.store.set_mode("plugin_entry", "always_ask")

    async def run(ledger: Any, runner: Any, **kwargs: Any) -> Any:
        return types.SimpleNamespace(success=True, data={})

    monkeypatch.setattr(plugin_runs, "audited_run_entry", run)
    monkeypatch.setattr(plugin_runs, "describe_result", lambda entry, outcome, lang=None: "ran")

    async def plugins() -> list[dict[str, Any]]:
        return [{"id": "weather_now", "entries": [{"id": "today"}]}]

    setup.desk._registry, setup.desk._runner = types.SimpleNamespace(plugins=plugins), object()
    commission, arguments = _commission(), {"plugin_id": "weather_now", "entry": "today"}
    await setup.desk.carry_out(commission, "plugin_try", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    assert [ask.category for ask in setup.asker.asked] == ["plugin_entry"]
    assert await setup.desk.carry_out(commission, "plugin_try", arguments, project="Weather", workdir=str(setup.mine)) == "ran"
    assert len(setup.asker.asked) == 1


async def test_an_answer_given_ahead_is_no_answer_once_the_settings_are_tightened(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    commission, arguments = _commission(), {"plugin_id": "weather_now"}
    await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    assert await setup.store.set_mode(PLUGIN_RUN, "deny")
    with pytest.raises(RuntimeError, match=DENIED_BY_SETTINGS):
        await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine))
    assert not any(call[0] == "reload" for call in setup.bench.calls)


async def test_the_question_about_packages_names_the_plugin_and_its_packages_and_no_lock_digest(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    await _do(setup, "plugin_run", plugin_id="weather_now")
    deps = setup.asker.asked[1]
    assert set(deps.detail) == {"tool", "title"} and deps.detail["title"].startswith("weather_now: requests")


async def test_a_check_another_commission_began_is_not_taken_up_and_one_left_over_is_dropped_with_its_commission(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "CHECK_WAIT_SECONDS", 0.05)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    release = asyncio.Event()

    async def slow(project_id: str) -> Any:
        setup.bench.calls.append(("precheck", project_id))
        await release.wait()
        return {"passed": True}

    setup.bench.precheck = slow  # type: ignore[method-assign]
    first, second = _commission("c1"), _commission("c2")
    args = {"plugin_id": "weather_now"}
    assert "still running" in await setup.desk.carry_out(first, "plugin_check", args, project="Weather", workdir=str(setup.mine))
    release.set()
    await asyncio.sleep(0)
    # Another commission starts its own, and is asked for it.
    assert '"passed": true' in await setup.desk.carry_out(second, "plugin_check", args, project="Weather", workdir=str(setup.mine))
    assert len([call for call in setup.bench.calls if call[0] == "precheck"]) == 2
    assert len(setup.asker.asked) == 2
    # The first never took its report up: dropped when it is over.
    setup.desk.forget("c1")
    assert setup.desk._checks == {}


async def test_switching_to_the_mode_a_running_plugin_has_asks_nothing_ahead(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    setup.bench.records[0]["in_development"] = True
    await setup.desk.carry_out(
        _commission(), "plugin_dev_mode", {"plugin_id": "weather_now", "on": True}, project="Weather",
        workdir=str(setup.mine), ahead=True,
    )
    assert setup.asker.asked == []


async def test_a_switch_whose_reload_fails_says_the_plugin_was_stopped_and_one_that_cannot_stop_says_so(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    setup.asker.answer = "session"
    record = setup.bench.records[0]

    async def reload_fails(project_id: str, on: bool) -> dict[str, Any]:
        # The workbench (#4289): the reload failed, the plugin was stopped, the state saved.
        record.update(in_development=on, running=False)
        return dict(record)

    setup.bench.set_in_development = reload_fails  # type: ignore[method-assign]
    said = await _do(setup, "plugin_dev_mode", plugin_id="weather_now", on=True)
    assert "reloading it failed" in said and "plugin_run to start it" in said

    record.update(running=True, in_development=True)

    async def cannot_stop(project_id: str, on: bool) -> dict[str, Any]:
        raise WorkbenchError("did not stop", code="PROJECT_STOP_FAILED", status=409)

    setup.bench.set_in_development = cannot_stop  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="was not switched: reloading the running plugin failed and it could not be stopped"):
        await _do(setup, "plugin_dev_mode", plugin_id="weather_now", on=False)
    # A plugin that reloads fine is just switched.
    record.update(running=True, in_development=False)

    async def reloads(project_id: str, on: bool) -> dict[str, Any]:
        record.update(in_development=on)
        return dict(record)

    setup.bench.set_in_development = reloads  # type: ignore[method-assign]
    assert await _do(setup, "plugin_dev_mode", plugin_id="weather_now", on=True) == "Development mode of weather_now is on."


async def test_a_try_is_not_sent_once_the_approval_it_rests_on_is_over_and_another_call_s_answer_is_left_for_it(setup, monkeypatch):
    from nekopower.host import plugin_runs

    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    wanted: list[bool] = []

    async def run(ledger: Any, runner: Any, **kwargs: Any) -> Any:
        wanted.append(kwargs["still_wanted"]())
        return types.SimpleNamespace(success=True, data={})

    monkeypatch.setattr(plugin_runs, "audited_run_entry", run)
    monkeypatch.setattr(plugin_runs, "describe_result", lambda entry, outcome, lang=None: "ran")

    async def plugins() -> list[dict[str, Any]]:
        return [{"id": "weather_now", "entries": [{"id": "today"}, {"id": "tomorrow"}]}]

    setup.desk._registry, setup.desk._runner = types.SimpleNamespace(plugins=plugins), object()
    assert await setup.store.set_mode("plugin_entry", "always_ask")
    commission = _commission()
    one = {"plugin_id": "weather_now", "entry": "today"}
    two = {"plugin_id": "weather_now", "entry": "tomorrow"}
    # dsh: both asked ahead, then carried out in turn.
    for arguments in (one, two):
        await setup.desk.carry_out(commission, "plugin_try", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    await setup.desk.carry_out(commission, "plugin_try", one, project="Weather", workdir=str(setup.mine))
    await setup.desk.carry_out(commission, "plugin_try", two, project="Weather", workdir=str(setup.mine))
    # The second used the answer given for it: nothing asked again; each was still wanted.
    assert len(setup.asker.asked) == 2 and wanted == [True, True]
    # An approval that is over: the run request is not wanted.
    gate = setup.gate
    monkeypatch.setattr(gate, "grant_active", lambda grant_id: False)
    await setup.desk.carry_out(commission, "plugin_try", one, project="Weather", workdir=str(setup.mine))
    assert wanted[-1] is False


async def test_the_wait_for_packages_counts_the_time_the_requests_take(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "DEPENDENCY_WAIT_SECONDS", 1.5)
    monkeypatch.setattr(plugin_dev, "DEPENDENCY_POLL_SECONDS", 0.1)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    setup.bench.plan_state = "planning"
    asked: list[float] = []

    async def slow(plugin_id: str, **kwargs: Any) -> dict[str, Any]:
        asked.append(kwargs.get("timeout", 0.0))
        await asyncio.sleep(0.5)  # each request takes a while; the sleeps between are nothing
        return {"plugin_id": plugin_id, "state": "planning", "pending": True}

    setup.bench.dependencies = slow  # type: ignore[method-assign]
    started = asyncio.get_running_loop().time()
    said = await _do(setup, "plugin_run", plugin_id="weather_now")
    assert "call plugin_run again" in said
    # Stopped by the time it took, not by the count of sleeps (which alone would be 15 requests).
    assert asyncio.get_running_loop().time() - started < 2.5 and len(asked) <= 3
    # (What is left of it, taken from a clock, may come out a hair above the whole: as the clock goes past a power of two.)
    assert all(timeout <= 1.5 + 1e-6 for timeout in asked)


# -- review round 3: on record, the approval looked at before each effect, the wait's own timeout ----


async def test_answers_asked_ahead_for_two_runs_of_one_plugin_are_taken_in_the_order_they_were_asked(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    answers = iter(["once", "deny"])

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        return next(answers)

    setup.gate.set_asker(asker)
    commission, arguments = _commission(), {"plugin_id": "weather_now"}
    for _ in range(2):
        await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    assert await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine))
    with pytest.raises(RuntimeError, match=DENIED_BY_USER):
        await setup.desk.carry_out(commission, "plugin_run", arguments, project="Weather", workdir=str(setup.mine))
    assert len(setup.asker.asked) == 2
    assert [call for call in setup.bench.calls if call[0] == "reload"] == [("reload", "weather_now")]


async def test_a_start_whose_approval_is_over_before_the_second_reload_does_not_start(setup, monkeypatch):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    planned = setup.bench.install_dependencies
    gate = setup.gate
    real = gate.grant_active

    async def install(plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        answer = await planned(plugin_id, confirm_lock_sha256)
        if confirm_lock_sha256 is not None:
            # The settings are tightened while the packages are installed.
            monkeypatch.setattr(gate, "grant_active", lambda grant_id: False)
        return answer

    setup.bench.install_dependencies = install  # type: ignore[method-assign]
    monkeypatch.setattr(gate, "grant_active", real)
    with pytest.raises(RuntimeError, match="the approval it rested on is over"):
        await _do(setup, "plugin_run", plugin_id="weather_now")
    # Installed (the user agreed to that), but not started on an approval that was over.
    assert [call for call in setup.bench.calls if call[0] == "reload"] == [("reload", "weather_now")]


async def test_a_wait_for_packages_that_runs_out_says_to_call_again_and_is_not_taken_for_an_unreachable_server(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    setup.bench.plan_state = "planning"

    async def timed_out(plugin_id: str, **_: Any) -> dict[str, Any]:
        raise WorkbenchError("no answer in time", code="timeout")

    setup.bench.dependencies = timed_out  # type: ignore[method-assign]
    assert "call plugin_run again" in await _do(setup, "plugin_run", plugin_id="weather_now")


async def test_starting_checking_and_installing_are_on_record_with_the_approval_they_rest_on(setup, tmp_path):
    from nekopower.host.ledger import Ledger

    ledger = Ledger(tmp_path / "ledger.db")
    try:
        commission, _ = await ledger.create(
            lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent", status="queued"
        )
        setup.desk._ledger = ledger
        setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
        setup.bench.pending.add("weather_now")
        args = {"plugin_id": "weather_now"}
        await setup.desk.carry_out(commission, "plugin_check", args, project="Weather", workdir=str(setup.mine))
        await setup.desk.carry_out(commission, "plugin_run", args, project="Weather", workdir=str(setup.mine))
        setup.asker.answer = "deny"
        with pytest.raises(RuntimeError):
            await setup.desk.carry_out(commission, "plugin_check", args, project="Weather", workdir=str(setup.mine))
        import asyncio

        await asyncio.sleep(0.05)  # (the refused check's row is closed by its own task)
        rows = await ledger.run(
            lambda db: db.execute(
                "SELECT kind,target,status,grant_id FROM host_calls WHERE kind='plugin_dev' ORDER BY seq"
            ).fetchall()
        )
        seen = [(row[0], row[1], row[2], bool(row[3])) for row in rows]
        assert seen == [
            ("plugin_dev", "plugin_check:weather_now", "completed", True),
            # The start, and inside it the install the user agreed to (asked each time: no grant).
            ("plugin_dev", "plugin_run:weather_now", "completed", True),
            ("plugin_dev", "plugin_dependencies:weather_now", "completed", False),
            ("plugin_dev", "plugin_check:weather_now", "denied", False),
        ]
    finally:
        await ledger.close()


async def test_an_answer_asked_ahead_and_never_used_lets_its_approval_go(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    commission = _commission()
    await setup.desk.carry_out(
        commission, "plugin_run", {"plugin_id": "weather_now"}, project="Weather", workdir=str(setup.mine), ahead=True
    )
    assert setup.gate._loans
    setup.desk.forget(commission.id)
    assert not setup.gate._loans


async def test_a_check_whose_record_cannot_be_written_fails_and_does_not_hang(setup, tmp_path, monkeypatch):
    import asyncio

    from nekopower.host import call_audit
    from nekopower.host.ledger import Ledger

    ledger = Ledger(tmp_path / "ledger.db")
    try:
        commission, _ = await ledger.create(
            lanlan_name="Lan", title="t", dispatch_text="t", source="dispatch", route="task_agent", status="queued"
        )
        setup.desk._ledger = ledger
        setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")

        async def full(*args: Any, **kwargs: Any) -> Any:
            raise call_audit.AuditFull()

        monkeypatch.setattr(call_audit, "start_call", full)
        with pytest.raises(call_audit.AuditFull):
            await asyncio.wait_for(
                setup.desk.carry_out(commission, "plugin_check", {"plugin_id": "weather_now"}, project="Weather",
                                     workdir=str(setup.mine)),
                timeout=5,
            )
        # Its approval was let go, and nothing was checked.
        assert not setup.gate._loans
        assert not any(call[0] == "precheck" for call in setup.bench.calls)
    finally:
        await ledger.close()



# -- the question about starting names the permissions not decided (told only) -------------------


async def test_the_question_about_starting_names_the_permissions_not_decided_and_is_as_it_was_without(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.add("plain", setup.mine / "plain", "Weather")
    network = {"id": "system.network:connect", "declared": True, "reason": "fetch the weather"}
    setup.bench.undecided = {"weather_now": [network]}
    await _do(setup, "plugin_run", plugin_id="weather_now")
    await _do(setup, "plugin_run", plugin_id="plain")
    told, plain = setup.asker.asked
    assert told.detail["permissions"] == [network] and "permissions_more" not in told.detail
    assert plain.detail == {"tool": "plugin_run", "title": "plain", "project": "Weather"}
    # Told only: nothing decided, and it started as the answer said.
    assert [call for call in setup.bench.calls if call[0] == "reload"] == [("reload", "weather_now"), ("reload", "plain")]


async def test_many_permissions_are_cut_with_how_many_more_and_a_read_that_fails_leaves_the_question_as_it_was(setup):
    from nekopower.host import plugin_dev

    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    many = [{"id": f"p{index}", "declared": False, "reason": ""} for index in range(plugin_dev.PERMISSIONS_TOLD + 3)]
    setup.bench.undecided = {"weather_now": many}
    setup.asker.answer = "once"
    await _do(setup, "plugin_run", plugin_id="weather_now")
    asked = setup.asker.asked[-1].detail
    assert len(asked["permissions"]) == plugin_dev.PERMISSIONS_TOLD and asked["permissions_more"] == 3

    async def unreadable(plugin_id: str, **_: Any) -> list[dict[str, Any]]:
        raise WorkbenchError("down", code="unreachable")

    setup.bench.undecided_permissions = unreadable  # type: ignore[method-assign]
    await _do(setup, "plugin_run", plugin_id="weather_now")
    assert "permissions" not in setup.asker.asked[-1].detail


async def test_the_workbench_reads_a_plugin_s_undecided_permissions_from_the_pending_list_with_their_reasons():
    # As the plugin manager's start dialog picks them (startRequest): what is to confirm, else what
    # an update asks for more, else the high-risk items the scan found for one that declares nothing.
    pending: dict[str, Any] = {
        "to_confirm": [{"plugin_id": "weather_now", "items": ["system.network:connect", "system.fs:write", "gone", "decided"]}],
        "upgraded": [{"plugin_id": "weather_now", "items": ["system.fs:read"]}, {"plugin_id": "other", "items": ["x"]}],
        "inferred": [
            {"plugin_id": "weather_now", "permission": "system.fs:write"},
            {"plugin_id": "weather_now", "permission": "system.clipboard:read"},
        ],
        "inferred_high": [{"plugin_id": "weather_now", "items": ["system.fs:write"]}],
        "first_use": [],
    }
    rows = [
        {"permission": "system.network:connect", "tier": "medium", "state": "undecided",
         "declared": {"level": "ask", "reason": "fetch the weather"}},
        {"permission": "system.fs:write", "tier": "high", "state": "undecided", "declared": None},
        {"permission": "system.fs:read", "tier": "low", "state": "undecided", "declared": {"level": "ask", "reason": "r"}},
        {"permission": "system.clipboard:read", "tier": "medium", "state": "undecided", "declared": None},
        {"permission": "decided", "tier": "high", "state": "allow", "declared": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/plugin-permissions/pending":
            return httpx.Response(200, json=pending)
        assert request.url.path == "/plugin-permissions/plugins/weather_now/panel"
        return httpx.Response(200, json={"rows": rows})

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    bench = Workbench(base_url="http://127.0.0.1:1", client_factory=factory)
    # What is to confirm, the most dangerous first; one the panel no longer has, or decided, is not told.
    assert await bench.undecided_permissions("weather_now") == [
        {"id": "system.fs:write", "declared": False, "reason": ""},
        {"id": "system.network:connect", "declared": True, "reason": "fetch the weather"},
    ]
    # Nothing to confirm: what the update asks for more.
    pending["to_confirm"] = []
    assert await bench.undecided_permissions("weather_now") == [{"id": "system.fs:read", "declared": True, "reason": "r"}]
    # It declares nothing: the high-risk items found, not the medium or low ones the dialog does not ask about.
    pending["upgraded"] = []
    assert await bench.undecided_permissions("weather_now") == [{"id": "system.fs:write", "declared": False, "reason": ""}]
    pending["inferred_high"] = []
    assert await bench.undecided_permissions("weather_now") == []


async def test_a_try_the_settings_or_the_user_refuse_is_not_called(setup, monkeypatch):
    from nekopower.host import plugin_runs

    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    ran: list[Any] = []

    async def run(ledger: Any, runner: Any, **kwargs: Any) -> Any:
        ran.append(kwargs)
        return types.SimpleNamespace(success=True, data={})

    monkeypatch.setattr(plugin_runs, "audited_run_entry", run)

    async def plugins() -> list[dict[str, Any]]:
        return [{"id": "weather_now", "entries": [{"id": "today"}]}]

    setup.desk._registry, setup.desk._runner = types.SimpleNamespace(plugins=plugins), object()
    assert await setup.store.set_mode("plugin_entry", "deny")
    with pytest.raises(RuntimeError, match=DENIED_BY_SETTINGS):
        await _do(setup, "plugin_try", plugin_id="weather_now", entry="today")
    assert await setup.store.set_mode("plugin_entry", "always_ask")
    setup.asker.answer = "deny"
    with pytest.raises(RuntimeError, match=DENIED_BY_USER):
        await _do(setup, "plugin_try", plugin_id="weather_now", entry="today")
    assert ran == []


# -- review round 5 --------------------------------------------------------------------------


async def test_a_new_look_ahead_does_not_give_an_earlier_answer_that_is_over_new_time_and_lets_its_approval_go(setup):
    now = [0.0]
    setup.desk._clock = lambda: now[0]
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.add("other_one", setup.mine / "other_one", "Weather")
    commission = _commission()
    await setup.desk.carry_out(commission, "plugin_run", {"plugin_id": "weather_now"}, project="Weather", workdir=str(setup.mine), ahead=True)
    now[0] += 100.0  # the first answer is over
    await setup.desk.carry_out(commission, "plugin_run", {"plugin_id": "other_one"}, project="Weather", workdir=str(setup.mine), ahead=True)
    # Only the new one is kept; the one over was let go with its approval.
    assert [item.key for item in setup.desk._rulings[commission.id]] == [("run", "plugin_run", "other_one")]
    assert len(setup.gate._loans) == 1
    # Its call asks again.
    await setup.desk.carry_out(commission, "plugin_run", {"plugin_id": "weather_now"}, project="Weather", workdir=str(setup.mine))
    assert len(setup.asker.asked) == 3


async def test_reading_the_permissions_to_tell_is_given_a_few_seconds_and_the_question_goes_on_without_them(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "PERMISSIONS_READ_SECONDS", 0.05)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")

    async def slow(plugin_id: str, **_: Any) -> list[dict[str, Any]]:
        await until_cut_off()
        return [{"id": "x", "declared": True, "reason": "r"}]

    setup.bench.undecided_permissions = slow  # type: ignore[method-assign]
    await asyncio.wait_for(_do(setup, "plugin_run", plugin_id="weather_now"), timeout=2)
    assert "permissions" not in setup.asker.asked[-1].detail


async def test_every_locked_package_is_named_in_the_question(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    planned = setup.bench.install_dependencies

    async def many(plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        answer = await planned(plugin_id, confirm_lock_sha256)
        if confirm_lock_sha256 is None:
            answer["packages"] = [{"name": f"pkg{index}", "version": "1.0", "size": 1} for index in range(60)]
        return answer

    setup.bench.install_dependencies = many  # type: ignore[method-assign]
    await _do(setup, "plugin_run", plugin_id="weather_now")
    title = setup.asker.asked[1].detail["title"]
    assert all(f"pkg{index} 1.0" in title for index in range(60)) and "+" not in title


async def test_adopting_a_plugin_whose_binding_to_this_project_is_broken_says_so(setup, tmp_path):
    setup.bench.add("deep", setup.mine / "sub" / "deep", "Weather")
    with pytest.raises(RuntimeError, match="binding is broken"):
        await _do(setup, "plugin_adopt", plugin_id="deep")


async def test_in_a_live_host_two_runs_asked_ahead_in_dsh_take_their_own_answers_in_turn(hosts, tmp_path):
    """Through the host's own entry points dsh uses: ``_rule_on_host_tool`` ahead, ``_cb_plugins`` for the call."""
    import asyncio

    from tests.unit.nekopower.test_host_staff import _file, _report, _two_members

    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, stays, _gone = await _two_members(hosts, tmp_path, {"the cart": __import__(
        "tests.unit.nekopower.fakes", fromlist=["ScriptedLLM"]).ScriptedLLM([[wait, *_report("done")]])})
    folder = Path((await host.space.get_project("Shop site")).workdir)
    bench = FakeWorkbench({"Shop site": folder})
    bench.add("shop_tool", folder / "shop_tool", "Shop site")
    host.task_agents.plugin_desk.workbench = bench
    commission = await _file(host, stays, "fix the cart")
    await wait_status(host, commission.id, "working")
    agents = host.task_agents
    call = {"tool": "more_tools", "arguments": {"tool": "plugin_run", "arguments": {"plugin_id": "shop_tool"}}}

    async def ahead(choice: str) -> None:
        ruling = asyncio.ensure_future(agents._rule_on_host_tool(commission.id, call))
        await wait_status(host, commission.id, "waiting_user")
        assert await host.answer(commission.id, "yes" if choice == "once" else "no", choice=choice)
        await ruling
        await wait_status(host, commission.id, "working")

    await ahead("once")
    await ahead("deny")
    payload = {"tool": "plugin_run", "arguments": {"plugin_id": "shop_tool"}}
    said = await agents._cb_plugins(stays, payload)
    assert "is running" in said["message"]
    with pytest.raises(RuntimeError, match="declined"):
        await agents._cb_plugins(stays, payload)
    # Asked twice, ahead only; one reload.
    assert [call for call in bench.calls if call[0] == "reload"] == [("reload", "shop_tool")]
    release.set()
    await wait_status(host, commission.id, "done")
    await let_go(host)


async def test_a_plugin_bound_elsewhere_while_the_user_was_asked_is_not_started_checked_or_switched(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    record = setup.bench.records[0]

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        # Meanwhile, someone binds it to another project.
        record["familiar_project"] = "Mail"
        return "once"

    setup.gate.set_asker(asker)
    for tool, extra in (("plugin_run", {}), ("plugin_check", {}), ("plugin_dev_mode", {"on": True})):
        record["familiar_project"], record["binding"] = "Weather", "valid"
        with pytest.raises(RuntimeError, match="belongs to another project"):
            await _do(setup, tool, plugin_id="weather_now", **extra)
    assert not any(call[0] in ("reload", "precheck", "dev") for call in setup.bench.calls)
    assert not setup.gate._loans


async def test_an_approval_over_while_the_binding_is_looked_up_again_starts_or_switches_nothing(setup, monkeypatch):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather", running=True)
    gate = setup.gate
    listed = setup.bench.projects
    looks = {"count": 0}

    async def projects() -> list[dict[str, Any]]:
        looks["count"] += 1
        if looks["count"] == 2:
            # The second look is the one after the user answered: the settings change meanwhile.
            monkeypatch.setattr(gate, "grant_active", lambda grant_id: False)
        return await listed()

    setup.bench.projects = projects  # type: ignore[method-assign]
    for tool, extra in (("plugin_run", {}), ("plugin_dev_mode", {"on": True})):
        looks["count"] = 0
        monkeypatch.setattr(gate, "grant_active", type(gate).grant_active.__get__(gate))
        with pytest.raises(RuntimeError, match="the approval it rested on is over"):
            await _do(setup, tool, plugin_id="weather_now", **extra)
    assert not any(call[0] in ("reload", "dev") for call in setup.bench.calls)


async def test_whose_each_plugin_is_counts_only_a_binding_that_holds():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/plugin-projects"
        return httpx.Response(200, json=[
            {"plugin_id": "a", "familiar_project": "Weather", "binding": "valid"},
            {"plugin_id": "b", "familiar_project": "Weather", "binding": "invalid"},
            {"plugin_id": "c", "familiar_project": None, "binding": None},
            # Two projects of the workbench with one id (``id_taken``) that do not agree: not known.
            {"plugin_id": "d", "familiar_project": "Weather", "binding": "valid"},
            {"plugin_id": "d", "familiar_project": None, "binding": None},
            {"plugin_id": "e", "familiar_project": "Weather", "binding": "valid"},
            {"plugin_id": "e", "familiar_project": "Weather", "binding": "valid"},
        ])

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    bench = Workbench(base_url="http://127.0.0.1:1", client_factory=factory)
    # Bound to no project (``NO_PROJECT``), unlike one whose binding does not hold.
    assert await bench.familiar_projects() == {"a": "Weather", "b": None, "c": "", "d": None, "e": "Weather"}


# -- review (maintainer, round 1) -------------------------------------------------------------


def test_a_preset_that_reads_only_has_none_of_the_plugin_tools_and_one_that_writes_no_file_makes_none():
    from nekopower.host.templates import builtin_templates

    made = builtin_templates()
    for name in ("scout", "planner"):
        assert "plugins" in made[name].withheld()
    assert "plugin_create" in made["inspector"].withheld() and "plugins" not in made["inspector"].withheld()
    # What runs a plugin's code is asked for, and stays with it.
    assert not {"plugin_run", "plugin_check", "plugin_try", "plugin_list"} & made["inspector"].withheld()
    assert not {"plugins", "plugin_create"} & made["worker"].withheld()


async def test_a_planner_of_a_project_is_refused_the_plugin_tools_by_the_host_as_well(hosts, tmp_path):
    import asyncio

    from tests.unit.nekopower.fakes import ScriptedLLM
    from tests.unit.nekopower.test_host_staff import _file, _planned, _report

    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, member, picks = await _planned(hosts, tmp_path, ScriptedLLM([[wait, *_report("planned")]]))
    host.task_agents.plugin_desk.workbench = bench = FakeWorkbench()
    commission = await _file(host, member, "plan the cart")
    await wait_status(host, commission.id, "working")
    assert "plugins" in picks.specs[0].disabled_tools
    with pytest.raises(RuntimeError, match="not for this session's preset"):
        await host.task_agents._cb_plugins(member, {"tool": "plugin_list", "arguments": {}})
    assert bench.calls == []
    release.set()
    await wait_status(host, commission.id, "done")
    await let_go(host)


async def test_a_check_left_when_its_commission_is_over_is_given_up_and_lets_its_approval_go(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "CHECK_WAIT_SECONDS", 0.05)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    hold = asyncio.Event()

    async def slow(project_id: str) -> Any:
        await hold.wait()
        return {}

    setup.bench.precheck = slow  # type: ignore[method-assign]
    commission = _commission("c9")
    assert "still running" in await setup.desk.carry_out(
        commission, "plugin_check", {"plugin_id": "weather_now"}, project="Weather", workdir=str(setup.mine)
    )
    assert setup.gate._loans
    setup.desk.forget("c9")
    await loop_waits.wait_until(lambda: not setup.desk._checks and not setup.gate._loans, 2.0)
    assert setup.desk._checks == {} and not setup.gate._loans


# -- review round 16 -------------------------------------------------------------------------


async def test_packages_of_a_plugin_bound_elsewhere_while_the_user_was_asked_about_them_are_not_installed(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    record = setup.bench.records[0]

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        if ask.category == PLUGIN_DEPENDENCIES:
            # Meanwhile, someone binds it to another project.
            record["familiar_project"] = "Mail"
        return "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="belongs to another project"):
        await _do(setup, "plugin_run", plugin_id="weather_now")
    assert ("deps", "weather_now", "abc") not in setup.bench.calls


async def test_a_check_still_running_is_kept_while_its_session_only_leaves_the_runtime_and_dropped_at_shutdown(setup, monkeypatch):
    import asyncio

    from nekopower.host import plugin_dev

    monkeypatch.setattr(plugin_dev, "CHECK_WAIT_SECONDS", 0.05)
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    hold = asyncio.Event()

    async def slow(project_id: str) -> Any:
        await hold.wait()
        return {"passed": True}

    setup.bench.precheck = slow  # type: ignore[method-assign]
    commission = _commission("c9")
    args = {"plugin_id": "weather_now"}
    assert "still running" in await setup.desk.carry_out(commission, "plugin_check", args, project="Weather", workdir=str(setup.mine))
    # It waits for the user, and its session leaves the runtime: the check goes on.
    setup.desk.forget("c9", checks=False)
    assert setup.desk._checks
    hold.set()
    assert '"passed": true' in await setup.desk.carry_out(commission, "plugin_check", args, project="Weather", workdir=str(setup.mine))
    assert len(setup.asker.asked) == 1
    # One not taken up when the host shuts down is given up.
    hold.clear()
    assert "still running" in await setup.desk.carry_out(commission, "plugin_check", args, project="Weather", workdir=str(setup.mine))
    setup.desk.forget_all()
    await loop_waits.wait_until(lambda: not setup.desk._checks and not setup.gate._loans, 2.0)
    assert setup.desk._checks == {} and not setup.gate._loans


async def test_the_host_keeps_a_commission_s_checks_while_its_session_leaves_the_runtime_and_drops_them_once_it_is_over(hosts, tmp_path):
    import asyncio

    from tests.unit.nekopower.fakes import ScriptedLLM
    from tests.unit.nekopower.test_host_staff import _file, _planned, _report

    release = asyncio.Event()

    async def wait() -> None:
        await release.wait()

    host, member, _picks = await _planned(hosts, tmp_path, ScriptedLLM([[wait, *_report("planned")]]))
    desk = host.task_agents.plugin_desk
    forgotten: list[tuple[str, bool]] = []
    original = desk.forget

    def forget(commission_id: str, *, checks: bool = True) -> None:
        forgotten.append((commission_id, checks))
        original(commission_id, checks=checks)

    desk.forget = forget  # type: ignore[method-assign]
    commission = await _file(host, member, "plan the cart")
    await wait_status(host, commission.id, "working")
    # Blocked (or failed), it may be taken up again when the user says more: its checks are kept.
    import dataclasses

    host.task_agents._on_commission_change(dataclasses.replace(commission, status="blocked"), "working")
    assert (commission.id, True) not in forgotten
    release.set()
    await wait_status(host, commission.id, "done")
    await let_go(host)
    # Over: its checks are dropped. Its session leaving the runtime drops only what was asked ahead.
    assert (commission.id, True) in forgotten
    assert sorted(forgotten) == [(commission.id, False), (commission.id, True)]


async def test_a_plugin_whose_package_plan_found_it_running_is_stopped_only_while_it_is_still_this_project_s(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.pending.add("weather_now")
    record = setup.bench.records[0]
    rebind = {"on": False}

    async def plan(plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        setup.bench.calls.append(("deps", plugin_id, str(confirm_lock_sha256)))
        if rebind["on"]:
            # While the plan was waited for, someone binds it to another project.
            record["familiar_project"] = "Mail"
        return {"plugin_id": plugin_id, "state": "failed", "pending": True, "error_code": "plugin_running"}

    setup.bench.install_dependencies = plan  # type: ignore[method-assign]
    said = await _do(setup, "plugin_run", plugin_id="weather_now")
    assert "was stopped so that its Python packages can be installed" in said
    assert ("stop", "weather_now") in setup.bench.calls

    setup.bench.calls.clear()
    rebind["on"] = True
    with pytest.raises(RuntimeError, match="belongs to another project"):
        await _do(setup, "plugin_run", plugin_id="weather_now")
    assert ("stop", "weather_now") not in setup.bench.calls


# -- the packages a check installs into vendor/ ---------------------------------


def _declare(folder: Path, *dependencies: str, raw: str | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{item}"' for item in dependencies)
    (folder / "pyproject.toml").write_text(
        raw if raw is not None else f'[project]\nname = "x"\ndependencies = [{listed}]\n', encoding="utf-8"
    )


async def test_a_check_asks_about_the_packages_it_installs_and_a_refusal_runs_no_check(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests>=2", "n-e-k-o", "httpx")

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        return "deny" if ask.category == PLUGIN_DEPENDENCIES else "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="not checked: the check installs the Python packages weather_now declares"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN, PLUGIN_DEPENDENCIES]
    # What sync installs: the host's own package is not.
    assert setup.asker.asked[1].detail == {"tool": "plugin_check", "title": "weather_now: httpx; requests>=2"}
    assert not any(call[0] == "precheck" for call in setup.bench.calls)


async def test_a_check_of_a_plugin_with_no_packages_of_its_own_asks_nothing_about_packages(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "n-e-k-o")
    assert '"ok": true' in await _do(setup, "plugin_check", plugin_id="weather_now")
    setup.bench.add("bare", setup.mine / "bare", "Weather")
    # No pyproject.toml: sync installs nothing.
    assert '"ok": true' in await _do(setup, "plugin_check", plugin_id="bare")
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN, PLUGIN_RUN]


async def test_packages_agreed_to_are_not_asked_again_in_the_commission_until_the_list_changes(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")
    await _do(setup, "plugin_check", plugin_id="weather_now")
    await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked].count(PLUGIN_DEPENDENCIES) == 1
    _declare(setup.mine / "weather_now", "requests", "httpx")
    await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked].count(PLUGIN_DEPENDENCIES) == 2
    # Another commission is asked for itself.
    await setup.desk.carry_out(
        _commission("c2"), "plugin_check", {"plugin_id": "weather_now"}, project="Weather", workdir=str(setup.mine)
    )
    assert [ask.category for ask in setup.asker.asked].count(PLUGIN_DEPENDENCIES) == 3
    # Once the commission is let go of, asked again.
    setup.desk.forget("c1")
    await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked].count(PLUGIN_DEPENDENCIES) == 4
    assert [call[0] for call in setup.bench.calls].count("precheck") == 5


async def test_a_pyproject_that_cannot_be_read_runs_no_check(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", raw="[project\ndependencies = [")
    with pytest.raises(RuntimeError, match="could not be read"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert not any(call[0] == "precheck" for call in setup.bench.calls)
    # Nor is the approval to run it kept.
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN]


async def test_a_plugin_bound_elsewhere_while_its_packages_were_asked_about_is_not_checked(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")
    record = setup.bench.records[0]

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        if ask.category == PLUGIN_DEPENDENCIES:
            record["familiar_project"] = "Mail"
        return "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="belongs to another project"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert not any(call[0] == "precheck" for call in setup.bench.calls)


async def test_the_packages_of_a_check_are_asked_ahead_in_dsh_and_not_again_by_the_call(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")
    commission, arguments = _commission(), {"plugin_id": "weather_now"}
    await setup.desk.carry_out(commission, "plugin_check", arguments, project="Weather", workdir=str(setup.mine), ahead=True)
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN, PLUGIN_DEPENDENCIES]
    assert '"ok": true' in await setup.desk.carry_out(commission, "plugin_check", arguments, project="Weather", workdir=str(setup.mine))
    assert len(setup.asker.asked) == 2


async def test_a_check_whose_run_approval_is_over_by_the_time_its_packages_are_agreed_to_is_not_run(setup, monkeypatch):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        if ask.category == PLUGIN_DEPENDENCIES:
            # The settings are tightened while the packages are asked about.
            monkeypatch.setattr(setup.gate, "grant_active", lambda grant_id: False)
        return "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="the approval it rested on is over"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert not any(call[0] == "precheck" for call in setup.bench.calls)


async def test_a_check_whose_run_approval_is_over_before_its_packages_are_asked_about_asks_nothing_more(setup, monkeypatch):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        # The settings are tightened right after the start was allowed.
        monkeypatch.setattr(setup.gate, "grant_active", lambda grant_id: False)
        return "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="the approval it rested on is over"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked] == [PLUGIN_RUN]
    assert not setup.desk._checks


async def test_packages_declared_after_they_were_agreed_to_are_not_installed_by_that_check(setup):
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    _declare(setup.mine / "weather_now", "requests")

    async def asker(commission_id: str, ask: Any) -> str:
        setup.asker.asked.append(ask)
        if ask.category == PLUGIN_DEPENDENCIES:
            # Changed once the user had seen the list.
            _declare(setup.mine / "weather_now", "requests", "httpx")
        return "once"

    setup.gate.set_asker(asker)
    with pytest.raises(RuntimeError, match="changed after they were agreed to"):
        await _do(setup, "plugin_check", plugin_id="weather_now")
    assert not any(call[0] == "precheck" for call in setup.bench.calls)
    # The next check asks about them as they are now.
    assert '"ok": true' in await _do(setup, "plugin_check", plugin_id="weather_now")
    assert [ask.category for ask in setup.asker.asked].count(PLUGIN_DEPENDENCIES) == 2


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ('[project]\ndependencies = ["requests>=2", "N_E.K-O>=1", "httpx[http2] ; python_version>\'3\'", "pkg @ https://x/y.whl", "  zope.interface >=2  ", "typing_extensions", "n_e_k_o"]\n', False),
        ('[project]\nname = "x"\n', False),
        ('project = 1\n', False),
        ('[project]\ndependencies = []\ndynamic = ["version"]\n', False),
        ('[tool.x]\ndependencies = ["requests"]\n[dependency-groups]\ndev = ["pytest"]\n[project.optional-dependencies]\nx = ["rich"]\n', False),
        # What sync refuses: the check is not run on a list sync would not install.
        ('[project]\ndependencies = ["requests>=2", " ", 3]\n', True),
        ('[project]\ndependencies = "requests"\n', True),
        ('[project]\ndependencies = ["not a ^ requirement"]\n', True),
        ('[project]\ndynamic = ["dependencies"]\n', True),
        ('[project]\ndynamic = "dependencies"\n', True),
        ('[project]\ndynamic = [1]\n', True),
        ('[project.dependencies]\nrequests = ">=2"\n', True),
    ],
)
def test_the_packages_a_check_lists_are_the_ones_sync_installs(tmp_path, text, refused):
    import tomllib

    from nekopower.host.plugin_dev import _declared_packages
    from plugin.neko_plugin_cli.core import vendor_sync

    path = tmp_path / "pyproject.toml"
    path.write_text(text, encoding="utf-8")

    def installed() -> list[str]:
        # As sync_vendor reads them.
        raw = vendor_sync.read_pyproject_bytes(path)
        return vendor_sync._filter_external(vendor_sync._dependencies_from_project(tomllib.loads(raw.decode("utf-8"))) or [])

    if refused:
        with pytest.raises(ValueError):
            installed()
        with pytest.raises(ValueError):
            _declared_packages(tmp_path)
    else:
        assert _declared_packages(tmp_path) == installed()


def test_no_pyproject_lists_no_packages_as_sync_installs_none(tmp_path):
    from nekopower.host.plugin_dev import _declared_packages
    from plugin.neko_plugin_cli.core import vendor_sync

    assert vendor_sync.read_pyproject_bytes(tmp_path / "pyproject.toml") is None
    assert _declared_packages(tmp_path) == []


def test_a_pyproject_that_is_not_a_file_is_refused_as_sync_refuses_it(tmp_path):
    from nekopower.host.plugin_dev import _declared_packages
    from plugin.neko_plugin_cli.core import vendor_sync

    (tmp_path / "pyproject.toml").mkdir()
    with pytest.raises(OSError):
        vendor_sync.read_pyproject_bytes(tmp_path / "pyproject.toml")
    with pytest.raises(OSError, match="regular file"):
        _declared_packages(tmp_path)


@pytest.mark.parametrize("tool", ["plugin_run", "plugin_check", "plugin_try", "plugin_dev_mode", "plugin_adopt"])
async def test_a_plugin_id_two_workbench_projects_carry_is_not_touched(setup, tool):
    # One is this project's; the other, with the same id (``id_taken``), is another's and may be the one that runs.
    setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    setup.bench.add("weather_now", setup.theirs / "weather_now", "Mail", running=True)
    extra = {"entry": "run"} if tool == "plugin_try" else {"on": False} if tool == "plugin_dev_mode" else {}
    with pytest.raises(RuntimeError, match="2 projects of the workbench carry the plugin id"):
        await _do(setup, tool, plugin_id="weather_now", **extra)
    assert setup.asker.asked == []
    assert [call[0] for call in setup.bench.calls] == ["list"]


@pytest.mark.parametrize("tool", ["plugin_run", "plugin_check", "plugin_try", "plugin_dev_mode"])
async def test_a_plugin_whose_id_another_installed_plugin_runs_under_is_not_touched(setup, tool):
    # Its only workbench project, but the plugin server runs an installed plugin under the id (``id_taken``).
    record = setup.bench.add("weather_now", setup.mine / "weather_now", "Weather")
    record["problem"] = "id_taken"
    extra = {"entry": "run"} if tool == "plugin_try" else {"on": False} if tool == "plugin_dev_mode" else {}
    with pytest.raises(RuntimeError, match="another plugin installed with the id 'weather_now'"):
        await _do(setup, tool, plugin_id="weather_now", **extra)
    assert setup.asker.asked == []
    assert [call[0] for call in setup.bench.calls] == ["list"]


def test_a_cut_precheck_report_keeps_its_stages_before_long_environment_issues(monkeypatch, tmp_path, capsys):
    # plugin_check keeps the start of the report; the git hints can be long, the gate results are what matter.
    from nekopower.host.plugin_dev import _cut
    from plugin.neko_plugin_cli import cli as neko_plugin_cli
    from plugin.neko_plugin_cli.commands import precheck_cmd

    plugin_dir = tmp_path / "weather_now"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "weather_now"\nname = "Weather"\nversion = "0.0.1"\ntype = "plugin"\n'
        'entry = "plugin.plugins.weather_now:WeatherPlugin"\n',
        encoding="utf-8",
    )
    hint = "git 工作区有未提交的改动 / uncommitted changes / コミットされていない変更があります。" * 4
    monkeypatch.setattr(
        precheck_cmd, "_diagnose_repository", lambda *_a, **_k: [("warning", f"{n}: {hint}") for n in range(60)]
    )
    outputs = {"lint": "All checks passed!", "sync": "synced 2 packages", "check": "release check passed: tests 3/3"}

    def fake_run(argv, **kwargs):
        # Each stage is a ``python -m plugin.neko_plugin_cli.cli <command> ...`` child.
        command = argv[argv.index("plugin.neko_plugin_cli.cli") + 1]
        return types.SimpleNamespace(returncode=0, stdout=outputs[command], stderr="")

    monkeypatch.setattr(precheck_cmd.subprocess, "run", fake_run)
    monkeypatch.delenv("NEKO_PLUGIN_UV", raising=False)
    assert neko_plugin_cli.main(["precheck", str(plugin_dir), "--json"]) == 0
    # As the workbench route hands it on: the last stdout line, parsed, and dumped again by plugin_check.
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    text = json.dumps(report, ensure_ascii=False)
    cut = _cut(text)
    assert len(cut) < len(text), "the environment issues should be long enough to be cut"
    assert '"passed": true' in cut
    assert json.dumps(report["stages"], ensure_ascii=False) in cut
    assert [stage["name"] for stage in report["stages"]] == ["lint", "sync", "release-check"]
