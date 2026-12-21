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

"""Plugins a task agent writes in the user's plugin workbench: the group ``plugins`` of ``more_tools``.

Nothing here is a workbench of its own. Every tool is one or two requests
to routes the plugin server already has for the workbench page and the
plugin manager, sent the way ``PluginRunner`` sends ``/runs``: a loopback
client with the internal-service signature, no ``Origin``, so the routes'
mutation guard takes it as the native caller it is.

* ``plugin_list``   - ``GET /plugin-projects``, the ones bound to the
  caller's project;
* ``plugin_create`` - ``POST /plugin-projects/create`` in the project's
  directory, bound to the project (its name and directory) with
  development mode on, in the one request;
* ``plugin_adopt``  - binds a workbench project already there to the
  caller's project (``PUT .../familiar-project``, name and directory); its
  id is not changed;
* ``plugin_check``  - ``POST /plugin-projects/{id}/precheck``, asked first
  (``PLUGIN_RUN``); its sync stage installs the Python packages the plugin
  declares into ``vendor/``, so those are shown to the user first as well
  (``PLUGIN_DEPENDENCIES``), read as ``neko-plugin sync`` reads them;
* ``plugin_run``    - ``POST /plugin/{id}/reload`` (which starts a stopped
  one), asked first (``PLUGIN_RUN``); a plugin whose locked Python packages
  are not installed is refused by the server with
  ``PLUGIN_PYTHON_DEPENDENCIES_PENDING``: the plan of
  ``/plugin/{id}/python-dependencies`` is shown to the user, and once they
  confirm it that route installs it, as the plugin manager does;
* ``plugin_try``    - one entry through ``/runs``, as the gateway calls it;
* ``plugin_dev_mode`` - ``PUT .../in-development``.

Which plugins a project has is told by the workbench alone (its records
name the project, and say whether the binding holds); the task agent space
keeps nothing of it. A tool that changes or runs a plugin takes only one
bound to the caller's project, with a binding that holds.

The guides for writing a plugin are the ones every scaffold carries
(``plugin/neko_plugin_cli/templates/agent_kit.py``): ``AGENTS.md`` and the
``neko-plugin`` skill in the new plugin's folder, which a task agent reads
with its file tools.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nekopower.host.permissions import PLUGIN_DEPENDENCIES, PLUGIN_RUN, PermissionDecision

logger = logging.getLogger(__name__)

DEPENDENCIES_PENDING = "PLUGIN_PYTHON_DEPENDENCIES_PENDING"
# A running plugin whose reload after a switch of its development mode failed, and that did not stop.
STOP_FAILED = "PROJECT_STOP_FAILED"
# The risk tiers of the plugin manager's permission dialogs, in the order they list them.
_TIER_ORDER = {"high": 0, "medium": 1, "low": 2}
# The guides a scaffold carries (``agent_kit.py``), relative to the plugin's folder.
KIT_GUIDES = ("AGENTS.md", ".agents/skills/neko-plugin/SKILL.md")
# How long a call waits for the plugin server to plan or install the locked
# packages before it says to call again. (A call that also plans and then
# installs may wait twice; in dsh, which gives a call under a minute, such a
# call is answered as failed and the next one finds the install under way.)
DEPENDENCY_WAIT_SECONDS = 40.0
DEPENDENCY_POLL_SECONDS = 1.0
# How many of a plugin's undecided permissions the question about starting it names.
PERMISSIONS_TOLD = 8
# How long the question about starting waits to read them; past it, it is asked without them.
PERMISSIONS_READ_SECONDS = 5.0
# How long a call waits for a precheck before it says to call again; within what dsh gives a call.
CHECK_WAIT_SECONDS = 40.0
# The precheck runs the Market CI gates (``NEKO_PLUGIN_PRECHECK_BUDGET``, 600 s).
_PRECHECK_TIMEOUT_SECONDS = 660.0
# How long the gateway's listing waits to know whose the plugins in development are.
FAMILIAR_PROJECTS_SECONDS = 5.0
_TIMEOUT_SECONDS = 60.0
# What of a precheck report or a run's result a model is given.
_REPORT_MAX_TOKENS = 1500


def plugin_dev_root() -> Path:
    """Return ``<data root>/plugin_dev``, where the projects for plugins task agents write have their folders.

    The one the plugin server uses as well (``utils.config_manager.get_plugin_dev_directory``).
    """
    from utils.config_manager import get_plugin_dev_directory

    return get_plugin_dev_directory()


class WorkbenchError(RuntimeError):
    """A route of the plugin server refused, or could not be reached."""

    def __init__(self, message: str, *, code: str = "", status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _error_of(response: Any) -> WorkbenchError:
    code = str(response.headers.get("X-Error-Code") or "")
    message = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        code = code or str(detail.get("code") or "")
        message = str(detail.get("message") or "")
    elif isinstance(detail, str):
        message = detail
    return WorkbenchError(message or f"HTTP {response.status_code}", code=code, status=response.status_code)


class Workbench:
    """The plugin server's routes for the workbench and for starting plugins, as the host calls them."""

    def __init__(self, *, base_url: str | None = None, client_factory: Callable[..., Any] | None = None) -> None:
        from nekopower.host.plugin_runs import _default_client_factory

        self._base_url = base_url
        self._client_factory = client_factory or _default_client_factory

    async def _request(self, method: str, path: str, body: Any = None, *, timeout: float = _TIMEOUT_SECONDS) -> Any:
        import httpx2 as httpx

        from nekopower.host.plugin_runs import plugin_server_url

        base = (self._base_url or plugin_server_url()).rstrip("/")
        try:
            async with self._client_factory(timeout=httpx.Timeout(timeout, connect=min(3.0, timeout)), proxy=None, trust_env=False) as client:
                response = await client.request(method, f"{base}{path}", json=body)
        except httpx.TimeoutException as exc:
            # Reached, but no answer in time: told apart from a server that cannot be reached.
            raise WorkbenchError(f"the plugin server did not answer in time ({type(exc).__name__})", code="timeout") from None
        except httpx.HTTPError as exc:
            raise WorkbenchError(f"the plugin server did not answer ({type(exc).__name__})", code="unreachable") from None
        if response.status_code >= 400:
            raise _error_of(response)
        try:
            return response.json()
        except ValueError:
            raise WorkbenchError("the plugin server answered with no JSON", code="bad_answer") from None

    async def projects(self) -> list[dict[str, Any]]:
        listed = await self._request("GET", "/plugin-projects")
        return [item for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []

    async def familiar_projects(self) -> dict[str, str | None]:
        """Which task agent project each workbench plugin is bound to, by plugin id (``GET /plugin-projects``).

        For the gateway, which serves a plugin in development to its own
        project alone, and one bound to none to every task agent
        (``NO_PROJECT``). Read with a short wait: the listing waits for it.
        None where it cannot be told: a binding that does not hold, or two
        projects of the workbench with the plugin's id that do not agree.
        """
        from nekopower.host.capabilities import NO_PROJECT

        listed = await self._request("GET", "/plugin-projects", timeout=FAMILIAR_PROJECTS_SECONDS)
        owners: dict[str, str | None] = {}
        for item in listed if isinstance(listed, list) else []:
            if isinstance(item, dict) and item.get("plugin_id"):
                plugin_id, owner = str(item["plugin_id"]), item.get("familiar_project")
                if owner is None or owner == "":
                    found: str | None = NO_PROJECT
                else:
                    # Only a binding that holds makes it a project's.
                    found = owner if isinstance(owner, str) and item.get("binding") == "valid" else None
                owners[plugin_id] = found if owners.get(plugin_id, found) == found else None
        return owners

    async def create(
        self,
        parent_dir: str,
        plugin_id: str,
        name: str,
        description: str,
        *,
        familiar_project: str | None = None,
        familiar_workdir: str | None = None,
        in_development: bool | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"parent_dir": parent_dir, "plugin_id": plugin_id, "name": name, "description": description}
        if familiar_project is not None:
            # Made, bound and in development in one step (the name and the directory go together).
            body.update(familiar_project=familiar_project, familiar_workdir=familiar_workdir, in_development=in_development)
        return await self._request("POST", "/plugin-projects/create", body)

    async def set_familiar_project(self, project_id: str, project: str | None, workdir: str | None = None) -> dict[str, Any]:
        """Bind a workbench project to a familiar project, by its name and its directory; both None unbinds."""
        body = {"familiar_project": project, "familiar_workdir": workdir if project is not None else None}
        return await self._request("PUT", f"/plugin-projects/{project_id}/familiar-project", body)

    async def set_in_development(self, project_id: str, on: bool) -> dict[str, Any]:
        return await self._request("PUT", f"/plugin-projects/{project_id}/in-development", {"in_development": on})

    async def precheck(self, project_id: str) -> Any:
        return await self._request("POST", f"/plugin-projects/{project_id}/precheck", timeout=_PRECHECK_TIMEOUT_SECONDS)

    async def reload(self, plugin_id: str) -> Any:
        return await self._request("POST", f"/plugin/{plugin_id}/reload")

    async def undecided_permissions(self, plugin_id: str, *, timeout: float = _TIMEOUT_SECONDS) -> list[dict[str, Any]]:
        """The plugin's permissions the user has not decided, as the plugin manager's start dialog lists them.

        As that dialog (``startRequest`` of the plugin manager) picks them
        from ``GET /plugin-permissions/pending``: the items to confirm before
        its first start, else those an update asks for more, else, for a
        plugin that declares nothing, the high-risk items the scan found
        (``inferred_high``; the medium and low ones it does not ask about).
        Of those, the ones the panel (``GET /plugin-permissions/plugins/{id}/panel``)
        still has and are still undecided, the most dangerous first, each
        with the reason its plugin.toml gives. Read only: nothing is decided here.
        """
        pending = await self._request("GET", "/plugin-permissions/pending", timeout=timeout)
        wanted: list[str] = []
        if isinstance(pending, dict):
            for group in ("to_confirm", "upgraded", "inferred_high"):
                wanted = [
                    str(one)
                    for item in pending.get(group) or []
                    if isinstance(item, dict) and item.get("plugin_id") == plugin_id
                    for one in item.get("items") or []
                ]
                if wanted:
                    break
        wanted = list(dict.fromkeys(wanted))
        if not wanted:
            return []
        panel = await self._request("GET", f"/plugin-permissions/plugins/{plugin_id}/panel", timeout=timeout)
        named = set(wanted)
        listed = []
        # In the panel's order, as the dialog lists its rows (one it no longer has is not told).
        for row in (panel.get("rows") if isinstance(panel, dict) else None) or []:
            if not isinstance(row, dict) or str(row.get("permission")) not in named or row.get("state") != "undecided":
                continue
            permission = str(row.get("permission"))
            named.discard(permission)
            declared = row.get("declared")
            reason = declared.get("reason") if isinstance(declared, dict) else None
            listed.append(
                {"id": permission, "declared": isinstance(declared, dict), "reason": str(reason or ""), "tier": row.get("tier")}
            )
        listed.sort(key=lambda item: _TIER_ORDER.get(item["tier"], len(_TIER_ORDER)))
        return [{key: item[key] for key in ("id", "declared", "reason")} for item in listed]

    async def stop(self, plugin_id: str) -> Any:
        return await self._request("POST", f"/plugin/{plugin_id}/stop")

    async def dependencies(self, plugin_id: str, *, timeout: float = _TIMEOUT_SECONDS) -> dict[str, Any]:
        timeout = min(timeout, _TIMEOUT_SECONDS)
        answer = await self._request("GET", f"/plugin/{plugin_id}/python-dependencies", timeout=timeout)
        return answer if isinstance(answer, dict) else {}

    async def install_dependencies(self, plugin_id: str, confirm_lock_sha256: str | None = None) -> dict[str, Any]:
        body = {"confirm_lock_sha256": confirm_lock_sha256} if confirm_lock_sha256 else None
        answer = await self._request("POST", f"/plugin/{plugin_id}/python-dependencies", body)
        return answer if isinstance(answer, dict) else {}


def bound_to(record: dict[str, Any], project: str) -> bool:
    """Whether a workbench record names this project of the task agent space as its own."""
    from nekopower.host.space import normalize_name

    owner = record.get("familiar_project")
    return isinstance(owner, str) and bool(owner) and normalize_name(owner) == normalize_name(project)


def _row(record: dict[str, Any]) -> str:
    state = "running" if record.get("running") else "loaded" if record.get("loaded") else "stopped"
    parts = [f"{record.get('plugin_id') or '?'} ({record.get('name') or ''}) [{state}]"]
    parts.append("development mode on" if record.get("in_development") else "development mode off")
    if record.get("binding") == "invalid":
        parts.append("binding broken: its folder is not in this project's folder")
    if record.get("status") not in (None, "ok"):
        parts.append(f"workbench says: {record.get('status')} {record.get('error') or ''}".strip())
    parts.append(f"folder {record.get('source_dir') or ''}")
    return " — ".join(parts)


def _within(path: Path, folder: str | None) -> bool:
    """Whether ``path`` is ``folder`` or below it (by the resolved paths); False without a folder."""
    if not folder:
        return False
    try:
        path.resolve().relative_to(Path(folder).resolve())
    except (OSError, ValueError):
        return False
    return True


def _cut(text: str, max_tokens: int = _REPORT_MAX_TOKENS) -> str:
    from utils.tokenize import truncate_to_tokens

    return truncate_to_tokens(text, max_tokens)


# What ``neko-plugin sync`` leaves out as given by the host (``vendor_sync._HOST_PROVIDED``).
_HOST_PROVIDED_PACKAGES = frozenset({"n-e-k-o"})


def _declared_packages(source_dir: Any) -> list[str]:
    """The packages the precheck's sync stage installs into ``vendor/``: read as ``neko-plugin sync`` reads them.

    The same rules as ``vendor_sync._dependencies_from_project`` and
    ``_filter_external`` (the host reaches the plugin server over HTTP and
    does not import its CLI; a test holds the two together):
    ``[project].dependencies`` alone, without the host's own package. No
    ``pyproject.toml``, nothing is installed; one that cannot be read, or
    that sync refuses (dynamic or malformed dependencies), raises, so that the
    check is not taken for one with no packages, nor asked about a list sync
    will not install.
    """
    import re
    import stat
    import tomllib

    from packaging.requirements import Requirement

    if not source_dir:
        raise ValueError("its folder is not known")
    pyproject = Path(str(source_dir)) / "pyproject.toml"
    try:
        mode = pyproject.stat().st_mode
    except FileNotFoundError:
        return []
    # As sync: a FIFO or device would block the read.
    if not stat.S_ISREG(mode):
        raise OSError("pyproject.toml must be a regular file")
    with pyproject.open("rb") as handle:
        project = tomllib.load(handle).get("project")
    if not isinstance(project, dict):
        return []
    dynamic = project.get("dynamic", [])
    if not isinstance(dynamic, list) or any(not isinstance(item, str) for item in dynamic):
        raise ValueError("pyproject.toml project.dynamic must be a list of strings")
    if "dependencies" in dynamic:
        raise ValueError("dynamic project.dependencies are not supported")
    declared = project.get("dependencies")
    if declared is None:
        return []
    if not isinstance(declared, list) or any(not isinstance(item, str) for item in declared):
        raise ValueError("pyproject.toml project.dependencies must be a list of strings")
    packages = []
    for item in declared:
        Requirement(item)
        name = re.split(r"[<>=!~;\[\s@]", item.strip(), maxsplit=1)[0].strip()
        if re.sub(r"[-_.]+", "-", name).lower() not in _HOST_PROVIDED_PACKAGES:
            packages.append(item.strip())
    return packages


def _packages_line(plan: dict[str, Any]) -> str:
    # Every package the lock installs: what the user allows is the whole lock. (A long line is cut in
    # the card's one line, and shown whole before it is allowed, as a long command is.)
    packages = [item for item in plan.get("packages") or [] if isinstance(item, dict)]
    shown = [f"{item.get('name')} {item.get('version') or ''}".strip() for item in packages]
    return ", ".join(shown) or "(none)"


@dataclass(slots=True)
class _Ruling:
    """What the user said ahead of a call in dsh (``ahead``), kept for the call that follows."""

    key: tuple[str, ...]
    decision: PermissionDecision
    until: float
    # Whether the settings it was given under still hold (``PermissionGate.current_rules``);
    # None for what no setting answers (the packages, asked each time).
    holds: Callable[[], bool] | None = None


class _Effect:
    """One thing a tool does to a plugin, on record (``call_audit``), and the approval it rests on."""

    def __init__(self, desk: "PluginDesk", record: Any) -> None:
        self._desk = desk
        self.record = record
        self.decision: PermissionDecision | None = None

    def rests_on(self, decision: PermissionDecision) -> None:
        """Note the approval this rests on; refused, it is on record as refused."""
        from nekopower.host.permissions import DENIED_BY_SETTINGS

        self.decision = decision
        if self.record is None:
            return
        self.record.grant_id = self._desk._permissions.authorization_ref(decision.grant_id)
        if not decision.allow:
            self.record.status = "denied"
            self.record.reason = "settings" if decision.reason == DENIED_BY_SETTINGS else "user"

    def still(self) -> None:
        """Refuse to go on once the approval this rests on is over (a run ended, the settings changed)."""
        grant = self.decision.grant_id if self.decision is not None else None
        if grant is not None and not self._desk._permissions.grant_active(grant):
            if self.record is not None:
                self.record.status, self.record.reason = "denied", "settings"
            raise RuntimeError(
                "not carried out: the approval it rested on is over (the settings changed, or the run it was "
                "given in ended); call again"
            )


def _held(desk: "PluginDesk", decision: PermissionDecision) -> None:
    """Refuse to go on once the approval ``decision`` gave is over, as ``_Effect.still`` does."""
    gate = _Effect(desk, None)
    gate.decision = decision
    gate.still()


class PluginDesk:
    """Carries out the tools of the group ``plugins`` for a task agent of a project."""

    def __init__(
        self,
        workbench: Workbench,
        *,
        permissions: Any,
        ledger: Any,
        runner: Any = None,
        registry: Any = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        host_root: Callable[[], Path] | None = None,
    ) -> None:
        self.workbench = workbench
        self._permissions = permissions
        self._ledger = ledger
        self._runner = runner
        self._registry = registry
        self._clock = clock
        self._sleep = sleep
        self._rulings: dict[str, list[_Ruling]] = {}
        # The host's own folder, where no plugin is made (``HostPaths.root``).
        self._host_root = host_root
        # Prechecks under way, by commission and workbench project: a call waits a while and,
        # when one takes longer, the next call of the same commission takes up the same one (a
        # check runs for minutes at most). Not another commission's: it was not asked about.
        self._checks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        # The declared packages a commission's user agreed a check may install, by plugin: asked
        # again once the list changes (``_agree_packages``).
        self._agreed_packages: dict[str, set[tuple[str, str]]] = {}

    def _now(self) -> float:
        return self._clock() if self._clock is not None else asyncio.get_running_loop().time()

    @asynccontextmanager
    async def _effect(self, commission: Any, tool: str, plugin_id: str) -> AsyncIterator[_Effect]:
        """Put one thing done to a plugin on record, as a plugin entry's call is; let go of its approval after."""
        from nekopower.host import call_audit

        effect: _Effect | None = None
        try:
            if self._ledger is None:
                effect = _Effect(self, None)
                yield effect
            else:
                async with call_audit.call(self._ledger, commission.id, "plugin_dev", f"{tool}:{plugin_id}") as record:
                    effect = _Effect(self, record)
                    yield effect
        finally:
            if effect is not None and effect.decision is not None:
                self._permissions.release_grant(effect.decision.grant_id)

    # -- what the workbench says of this project ----------------------------

    async def _find(self, plugin_id: str) -> dict[str, Any] | None:
        """The workbench project of a plugin; refused when two carry its id (``id_taken``): which one the
        plugin server runs under that id cannot be told from here, and it may be another project's."""
        found = [item for item in await self.workbench.projects() if item.get("plugin_id") == plugin_id]
        if len(found) > 1:
            raise RuntimeError(
                f"{len(found)} projects of the workbench carry the plugin id {plugin_id!r}, so which one runs under "
                "it cannot be told: nothing is done with it from here. Tell the user to remove or rename one of them "
                "in the workbench."
            )
        return found[0] if found else None

    async def _own(self, project: str, plugin_id: str) -> dict[str, Any]:
        """Return the workbench record of a plugin bound to ``project`` with a binding that holds; refuse any other."""
        plugin_id = str(plugin_id or "").strip()
        if not plugin_id:
            raise RuntimeError("plugin_id must be the id of a plugin of the workbench (from plugin_list)")
        record = await self._find(plugin_id)
        if record is None:
            raise RuntimeError(f"the workbench has no plugin {plugin_id!r}; plugin_list names this project's plugins")
        if not bound_to(record, project):
            owner = record.get("familiar_project")
            if owner:
                raise RuntimeError(
                    f"the plugin {plugin_id!r} belongs to another project; only the plugins of this project "
                    "can be changed, run or tried from here"
                )
            raise RuntimeError(
                f"the plugin {plugin_id!r} is not bound to this project; plugin_adopt takes it, when its folder "
                "is in this project's folder"
            )
        if record.get("binding") != "valid":
            raise RuntimeError(
                f"the binding of the plugin {plugin_id!r} is broken: its folder is not this project's folder or "
                "one directly in it. Nothing is changed by itself; tell the user."
            )
        if record.get("problem") == "id_taken":
            # The plugin server runs another plugin under this id (installed, or another folder): what is
            # done by the id would be done to that one.
            raise RuntimeError(
                f"another plugin installed with the id {plugin_id!r} is the one the plugin server runs under it, "
                "not this project's: nothing is done with it from here. Tell the user to remove or rename one "
                "of the two."
            )
        return record

    # -- the tools ----------------------------------------------------------

    async def carry_out(
        self,
        commission: Any,
        tool: str,
        arguments: dict[str, Any],
        *,
        project: str,
        workdir: str | None,
        ahead: bool = False,
        own_workdir: str | None = None,
    ) -> str:
        """Carry out one tool; returns what the model is told, raises ``RuntimeError`` with why it is refused.

        ``ahead`` (dsh, ``_rule_on_host_tool``): only what ``plugin_run``
        asks the user is asked, and kept for the call that follows.
        ``own_workdir`` is where the caller itself works, which is told
        apart from the project's folder.
        """
        if ahead:
            earlier = {id(item) for item in self._rulings.get(commission.id, [])}
            try:
                await self._ask_ahead(commission, tool, arguments, project)
            except WorkbenchError:
                # The call says what the workbench says.
                pass
            finally:
                # Each answer this look ahead gave holds from its end, not from when it was given:
                # planning the packages after the first may take a while. Earlier ones keep their
                # own time, and those over by now are let go.
                self._renew(commission.id, earlier)
            return ""
        # What was answered ahead and still holds as this call begins holds for the whole call
        # (it may plan the packages again before it installs them). What the call uses is taken
        # (``_ruled``); what it did not use is left for the call it was asked for, as it was.
        now = self._now()
        held = [(item, item.until) for item in self._rulings.get(commission.id, []) if item.until > now]
        for item, _until in held:
            item.until = float("inf")
        try:
            return await self._carry_out(commission, tool, arguments, project=project, workdir=workdir, own_workdir=own_workdir)
        finally:
            for item, until in held:
                item.until = until

    async def _ask_ahead(self, commission: Any, tool: str, arguments: dict[str, Any], project: str) -> None:
        """Ask now what the call of ``tool`` would ask the user, and keep the answers for it (dsh)."""
        if tool not in ("plugin_run", "plugin_check", "plugin_dev_mode", "plugin_try"):
            return
        record = await self._own(project, arguments.get("plugin_id"))
        plugin_id = str(record.get("plugin_id"))
        if tool == "plugin_try":
            await self._clear_try(commission, plugin_id, str(arguments.get("entry") or "").strip(), ahead=True)
            return
        if tool == "plugin_dev_mode" and (
            not record.get("running") or bool(record.get("in_development")) == (arguments.get("on") is True)
        ):
            # Switching one that does not run, or to what it is, reloads nothing: nothing is asked.
            return
        if tool == "plugin_check" and (commission.id, str(record.get("project_id"))) in self._checks:
            # The call takes up the check under way.
            return
        allowed = (await self._clear_run(commission, record, project, tool=tool, ahead=True)).allow
        if allowed and tool == "plugin_check":
            try:
                await self._agree_packages(commission, record, ahead=True)
            except RuntimeError:
                # The call says why.
                pass
        if allowed and tool == "plugin_run" and (await self.workbench.dependencies(plugin_id)).get("pending"):
            await self._install_dependencies(commission, plugin_id, ahead=True)

    async def _carry_out(
        self,
        commission: Any,
        tool: str,
        arguments: dict[str, Any],
        *,
        project: str,
        workdir: str | None,
        own_workdir: str | None,
    ) -> str:
        try:
            if tool == "plugin_list":
                return await self._list(project)
            if tool == "plugin_create":
                return await self._create(project, workdir, arguments, own_workdir)
            if tool == "plugin_adopt":
                return await self._adopt(project, workdir, arguments)
            if tool == "plugin_check":
                return await self._check(commission, project, arguments)
            if tool == "plugin_run":
                return await self._run(commission, project, arguments)
            if tool == "plugin_try":
                return await self._try(commission, project, arguments)
            if tool == "plugin_dev_mode":
                return await self._dev_mode(commission, project, arguments)
        except WorkbenchError as exc:
            raise RuntimeError(f"the plugin workbench refused: {exc.code + ': ' if exc.code else ''}{exc}") from None
        raise RuntimeError(f"no tool {tool!r} in the group plugins")

    async def _list(self, project: str) -> str:
        own = [item for item in await self.workbench.projects() if bound_to(item, project)]
        if not own:
            return "This project has no plugin in the workbench yet (plugin_create makes one, plugin_adopt takes one)."
        return "\n".join(_row(item) for item in own)

    async def _create(
        self, project: str, workdir: str | None, arguments: dict[str, Any], own_workdir: str | None = None
    ) -> str:
        from nekopower.host.paths import HostPaths

        if not workdir:
            raise RuntimeError("this project has no folder of its own to make a plugin in")
        folder = Path(workdir)
        try:
            # The host's own folder is refused by the plugin server too; said here as what to do.
            folder.resolve().relative_to((self._host_root or HostPaths().root)().resolve())
        except ValueError:
            pass
        else:
            raise RuntimeError(
                "this project's folder is among the host's own files, where no plugin can be made. A project for "
                'a plugin is made with the staff tool project and plugin "new"; or the user gives this project '
                "another folder."
            )
        plugin_id = str(arguments.get("plugin_id") or "").strip()
        # Made by a task agent: its project's, and in development until someone turns that off.
        created = await self.workbench.create(
            str(folder),
            plugin_id,
            str(arguments.get("name") or plugin_id).strip(),
            str(arguments.get("description") or "").strip(),
            familiar_project=project,
            familiar_workdir=str(folder),
            in_development=True,
        )
        target = str(created.get("project_dir") or folder / plugin_id)
        guides = ", ".join(str(Path(target) / item) for item in KIT_GUIDES)
        made = (
            f"Made the plugin {plugin_id} in {target}, bound to this project, development mode on (the task brain "
            "and the main conversation do not use it meanwhile). "
        )
        if not _within(Path(target), own_workdir):
            # A task agent that made a project of its work stays in its own folder (nothing it is at
            # is moved): each file it wrote in the plugin's would be put to the user.
            return made + (
                "You work in another folder, so every file you wrote there would be asked of the user: hand "
                "the commission over with the staff tool hand. A new member starts in the project's folder; "
                f"tell it what the plugin is to do, to read {guides} first, and to plugin_check, plugin_run "
                "and plugin_try it."
            )
        return made + (
            f"Read {guides} before writing its code: they say how a plugin is written and checked. Then "
            "plugin_check, plugin_run, plugin_try."
        )

    async def _adopt(self, project: str, workdir: str | None, arguments: dict[str, Any]) -> str:
        plugin_id = str(arguments.get("plugin_id") or "").strip()
        record = await self._find(plugin_id)
        if record is None:
            raise RuntimeError(f"the workbench has no plugin {plugin_id!r}")
        if bound_to(record, project):
            if record.get("binding") != "valid":
                raise RuntimeError(
                    f"the plugin {plugin_id!r} is bound to this project, but the binding is broken: its folder is "
                    "not this project's folder or one directly in it. Nothing is changed by itself; tell the user."
                )
            return f"The plugin {plugin_id} is this project's already."
        if record.get("familiar_project"):
            raise RuntimeError(f"the plugin {plugin_id!r} belongs to another project; it is not taken from there")
        if not workdir:
            raise RuntimeError("this project has no folder of its own for a plugin to be in")
        bound = await self.workbench.set_familiar_project(str(record.get("project_id")), project, workdir)
        if isinstance(bound, dict) and bound.get("binding") != "valid":
            # Its folder is elsewhere: the binding would not hold. Left as it was.
            await self.workbench.set_familiar_project(str(record.get("project_id")), None)
            raise RuntimeError(
                f"the plugin {plugin_id!r} lives in {record.get('source_dir')}, which is not this project's folder or "
                'one directly in it. A project of its own for it is made with the staff tool project and plugin '
                f'"{plugin_id}" (from a task agent of no project).'
            )
        return f"The plugin {plugin_id} is this project's now; its id and its development mode are as they were."

    async def _check(self, commission: Any, project: str, arguments: dict[str, Any]) -> str:
        """Run the workbench's precheck; it runs the plugin's own tests, so it is asked as ``plugin_run``.

        A check that takes longer than a call should wait (dsh gives one
        under a minute) goes on, and the next call takes it up.
        """
        record = await self._own(project, arguments.get("plugin_id"))
        project_id = str(record.get("project_id"))
        key = (str(commission.id), project_id)
        check = self._checks.get(key)
        taken_up = check is not None
        if check is None:
            plugin_id = str(record.get("plugin_id"))
            decision = await self._clear_run(commission, record, project, tool="plugin_check", ahead=False)
            if not decision.allow:
                async with self._effect(commission, "plugin_check", plugin_id) as refused:
                    refused.rests_on(decision)
                raise RuntimeError(f"not checked: {decision.reason or 'declined'}")
            try:
                # Looked at again once the user answered: it may have been bound elsewhere meanwhile.
                record = await self._own(project, plugin_id)
                # Its sync stage installs the packages it declares: those are asked about too,
                # while the approval to run it still holds; and the binding looked at once more.
                _held(self, decision)
                agreed = await self._agree_packages(commission, record, ahead=False)
                if agreed is not None:
                    await self._own(project, plugin_id)
                    _held(self, decision)
            except BaseException:
                self._permissions.release_grant(decision.grant_id)
                raise

            async def checked() -> Any:
                # On record for as long as the check runs; the approval is the task's to let go of.
                try:
                    async with self._effect(commission, "plugin_check", plugin_id) as effect:
                        effect.rests_on(decision)
                        effect.still()
                        # Read once more just before the check starts: what it installs is what was agreed
                        # to (a change made after the answer is asked about by the next check).
                        if await self._packages_listed(record) != (agreed or ""):
                            raise RuntimeError(
                                f"not checked: the Python packages {plugin_id} declares changed after they were "
                                "agreed to; plugin_check again to be asked about them as they are now."
                            )
                        # (And the approval once more, after that read.)
                        effect.still()
                        return await self.workbench.precheck(project_id)
                finally:
                    self._permissions.release_grant(decision.grant_id)

            check = asyncio.ensure_future(checked())
            # (Its outcome is read by the call that takes it up; one nobody takes up is let go.)
            check.add_done_callback(lambda task: task.cancelled() or task.exception())
            self._checks[key] = check
        await asyncio.wait({check}, timeout=CHECK_WAIT_SECONDS)
        if not check.done():
            return f"The check of {record.get('plugin_id')} is still running: call plugin_check again in a while for its report."
        self._checks.pop(key, None)
        report = check.result()
        text = _cut(json.dumps(report, ensure_ascii=False) if not isinstance(report, str) else report)
        if taken_up:
            # Of the code as it was when the check began: a change made since is not in it.
            return f"(The check begun by an earlier call, of the code as it was then; check again after a change.)\n{text}"
        return text

    async def _packages_listed(self, record: dict[str, Any]) -> str:
        """The packages a check of ``record`` installs, one per line, sorted; raises when they cannot be read."""
        plugin_id = str(record.get("plugin_id"))
        try:
            packages = await asyncio.to_thread(_declared_packages, record.get("source_dir"))
        except Exception as exc:  # noqa: BLE001 - unreadable is not "no packages"
            raise RuntimeError(
                f"not checked: the Python packages {plugin_id} declares in its pyproject.toml could not be read "
                f"({type(exc).__name__}: {exc}); the check installs them, so it is not run until they can be. "
                "Fix pyproject.toml, then plugin_check again."
            ) from None
        return "\n".join(sorted(packages))

    async def _agree_packages(self, commission: Any, record: dict[str, Any], *, ahead: bool) -> str | None:
        """Have the user agree to the packages a check installs into ``vendor/``; the list, or None if none.

        Asked when the list is not one the commission's user already agreed
        to for this plugin, as the locked packages are before an install;
        refused, or not readable, the check is not run (raises). ``ahead``
        (dsh): asked only, the answer kept for the call that follows.
        """
        from nekopower.host.permissions import DENIED_BY_USER

        plugin_id = str(record.get("plugin_id"))
        listed = await self._packages_listed(record)
        if not listed:
            return None
        agreed = (plugin_id, listed)
        if agreed in self._agreed_packages.get(str(commission.id), set()):
            return listed
        # (A constraint may hold a comma: the packages are told apart by "; ".)
        line = "; ".join(listed.split("\n"))
        detail = {"tool": "plugin_check", "title": f"{plugin_id}: {line}"}
        decision = await self._decide(
            commission,
            ("declared", plugin_id, listed),
            lambda: self._permissions.ask_each_time(commission.id, PLUGIN_DEPENDENCIES, detail=detail),
            ahead=ahead,
        )
        if ahead:
            return listed
        async with self._effect(commission, "plugin_dependencies", plugin_id) as effect:
            effect.rests_on(decision)
            if not decision.allow:
                said = "the user declined" if decision.reason == DENIED_BY_USER else decision.reason or "declined"
                raise RuntimeError(
                    f"not checked: the check installs the Python packages {plugin_id} declares, and those were not "
                    f"agreed to ({said}): {line}"
                )
        self._agreed_packages.setdefault(str(commission.id), set()).add(agreed)
        return listed

    async def _dev_mode(self, commission: Any, project: str, arguments: dict[str, Any]) -> str:
        record = await self._own(project, arguments.get("plugin_id"))
        on = arguments.get("on") is True
        plugin_id, mode = str(record.get("plugin_id")), "on" if on else "off"
        async with self._effect(commission, "plugin_dev_mode", plugin_id) as effect:
            if record.get("running") and bool(record.get("in_development")) != on:
                # The plugin server reloads a running plugin whose development mode is switched: it
                # starts the code as it now is, which is asked as ``plugin_run``.
                decision = await self._clear_run(commission, record, project, tool="plugin_dev_mode", ahead=False)
                effect.rests_on(decision)
                if not decision.allow:
                    raise RuntimeError(f"not switched (it would reload the running plugin): {decision.reason or 'declined'}")
                # Looked at again once the user answered: it may have been bound elsewhere meanwhile;
                # and the approval after that look.
                record = await self._own(project, plugin_id)
                effect.still()
            return await self._switch(record, on, plugin_id, mode)

    async def _switch(self, record: dict[str, Any], on: bool, plugin_id: str, mode: str) -> str:
        try:
            after = await self.workbench.set_in_development(str(record.get("project_id")), on)
        except WorkbenchError as exc:
            if exc.code != STOP_FAILED:
                raise
            # Neither reloaded nor stopped: the workbench put the record back to what runs.
            raise RuntimeError(
                f"development mode of {plugin_id} was not switched: reloading the running plugin failed and it "
                "could not be stopped, so it runs as before with development mode as it was. Tell the user; fix "
                "its code, plugin_check, then try the switch again."
            ) from None
        if record.get("running") and isinstance(after, dict) and after.get("running") is False:
            # The switch reloaded it, the reload failed (its code does not load), and it was stopped.
            return (
                f"Development mode of {plugin_id} is {mode}, but reloading it failed (its code does not load) and "
                "it was stopped. Fix its code, plugin_check, then plugin_run to start it."
            )
        return f"Development mode of {plugin_id} is {mode}."

    # -- running ------------------------------------------------------------

    def _ruled(self, commission_id: str, key: tuple[str, ...]) -> PermissionDecision | None:
        now = self._now()
        # An answer given under settings that changed since is no answer any more: asked again.
        kept = []
        for item in self._rulings.get(commission_id, []):
            if item.until > now and (item.holds is None or item.holds()):
                kept.append(item)
            else:
                self._permissions.release_grant(item.decision.grant_id)
        found = next((item for item in kept if item.key == key), None)
        if found is not None:
            kept.remove(found)
        if kept:
            self._rulings[commission_id] = kept
        else:
            self._rulings.pop(commission_id, None)
        return found.decision if found is not None else None

    def _keep(
        self, commission_id: str, key: tuple[str, ...], decision: PermissionDecision, holds: Callable[[], bool] | None
    ) -> None:
        from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

        self._rulings.setdefault(commission_id, []).append(
            _Ruling(key, decision, self._now() + GATEWAY_CLEARED_CALL_SECONDS, holds)
        )

    def _renew(self, commission_id: str, earlier: set[int]) -> None:
        from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

        now = self._now()
        kept = []
        for ruling in self._rulings.get(commission_id, []):
            if id(ruling) not in earlier:
                ruling.until = now + GATEWAY_CLEARED_CALL_SECONDS
            elif ruling.until <= now:
                self._permissions.release_grant(ruling.decision.grant_id)
                continue
            kept.append(ruling)
        if kept:
            self._rulings[commission_id] = kept
        else:
            self._rulings.pop(commission_id, None)

    def forget(self, commission_id: str, *, checks: bool = True) -> None:
        """Drop what was asked ahead for a commission, and, once it is over, the checks it did not take up.

        ``checks=False`` where only its session leaves the runtime (it waits for the user, or is blocked, say):
        the commission goes on, and its next plugin_check takes up the check still running.
        """
        for item in self._rulings.pop(commission_id, []):
            self._permissions.release_grant(item.decision.grant_id)
        self._agreed_packages.pop(str(commission_id), None)
        if not checks:
            return
        for key in [key for key in self._checks if key[0] == str(commission_id)]:
            # Its report is for nobody now: the wait is given up, which lets go of its approval and
            # closes its record. (The plugin server finishes a check it began.)
            check = self._checks.pop(key, None)
            if check is not None and not check.done():
                check.cancel()

    def forget_all(self) -> None:
        """At shutdown: what every commission asked ahead, and every check not taken up."""
        for commission_id in {*self._rulings, *self._agreed_packages, *(key[0] for key in self._checks)}:
            self.forget(commission_id)

    async def _decide(
        self,
        commission: Any,
        key: tuple[str, ...],
        ask: Callable[[], Any],
        *,
        ahead: bool,
        category: str | None = None,
    ) -> PermissionDecision:
        decision = None if ahead else self._ruled(commission.id, key)
        if decision is None:
            holds = self._permissions.current_rules(commission.id, category) if ahead and category else None
            decision = await ask()
            if ahead:
                self._keep(commission.id, key, decision, holds)
        return decision

    async def _clear_run(
        self, commission: Any, record: dict[str, Any], project: str, *, tool: str = "plugin_run", ahead: bool
    ) -> PermissionDecision:
        """Ask whether the code of a plugin of the project may run: to start or reload it, or to check it."""
        from nekopower.host.permissions import GrantScope

        plugin_id = str(record.get("plugin_id"))
        detail: dict[str, Any] = {"tool": tool, "title": plugin_id, "project": project}
        if tool == "plugin_run":
            detail.update(await self._permissions_to_tell(plugin_id))
        # Scoped and held, as a plugin entry's call is: what it does is done only while the approval holds.
        return await self._decide(
            commission,
            ("run", tool, plugin_id),
            lambda: self._permissions.check(
                commission.id, PLUGIN_RUN, scope=GrantScope(PLUGIN_RUN, f"plugin:{plugin_id}"), hold_once=True, detail=detail
            ),
            ahead=ahead,
            category=PLUGIN_RUN,
        )

    async def _permissions_to_tell(self, plugin_id: str) -> dict[str, Any]:
        """What the plugin may use that the user has not decided, for the question about starting it.

        The permissions not decided are told before it starts, and no
        decision is written for the user: it starts as the answer says,
        and the user decides them in the plugin manager. Plugin permissions
        are recorded and not enforced as yet (``capability_gate.REFUSES_CALLS``).
        Once they are enforced, this is to change: write the user's
        answers back to the permission records (as the plugin manager's
        start dialog does), or not start while any is undecided. At most
        ``PERMISSIONS_TOLD`` are named, with how many more there are. Not
        read, it is not told: the question is asked as it was.
        """
        try:
            # Both reads within a few seconds, well inside what dsh gives a call: the question
            # is not held up by a plugin server that is slow to say.
            undecided = await asyncio.wait_for(
                self.workbench.undecided_permissions(plugin_id, timeout=PERMISSIONS_READ_SECONDS),
                timeout=PERMISSIONS_READ_SECONDS,
            )
        except (WorkbenchError, TimeoutError):
            return {}
        if not undecided:
            return {}
        told: dict[str, Any] = {"permissions": undecided[:PERMISSIONS_TOLD]}
        if len(undecided) > PERMISSIONS_TOLD:
            told["permissions_more"] = len(undecided) - PERMISSIONS_TOLD
        return told

    async def _clear_try(self, commission: Any, plugin_id: str, entry_id: str, *, ahead: bool) -> PermissionDecision:
        """Ask as the gateway asks for a call of a plugin entry (``CapabilityGateway._permit``)."""
        from nekopower.host.capabilities import KIND_PLUGIN_ENTRY
        from nekopower.host.permissions import GrantScope

        capability = f"plugin:{plugin_id}:{entry_id}"
        return await self._decide(
            commission,
            ("try", plugin_id, entry_id),
            lambda: self._permissions.check(
                commission.id,
                "plugin_entry",
                scope=GrantScope(KIND_PLUGIN_ENTRY, capability),
                hold_once=True,
                detail={"tool": "plugin_try", "capability": capability, "title": f"{plugin_id}: {entry_id}"},
            ),
            ahead=ahead,
            category="plugin_entry",
        )

    async def _run(self, commission: Any, project: str, arguments: dict[str, Any]) -> str:
        record = await self._own(project, arguments.get("plugin_id"))
        plugin_id = str(record.get("plugin_id"))
        async with self._effect(commission, "plugin_run", plugin_id) as effect:
            decision = await self._clear_run(commission, record, project, ahead=False)
            effect.rests_on(decision)
            if not decision.allow:
                raise RuntimeError(f"not started: {decision.reason or 'declined'}")
            try:
                # Looked at again once the user answered: it may have been bound elsewhere meanwhile;
                # and the approval after that look (the settings may have changed while it was had).
                await self._own(project, plugin_id)
                effect.still()
                await self.workbench.reload(plugin_id)
            except WorkbenchError as exc:
                if exc.code != DEPENDENCIES_PENDING:
                    raise
                installed = await self._install_dependencies(commission, plugin_id, running=effect, project=project)
                if installed is not None:
                    return installed
                # (The packages took a while: the binding and then the approval are looked at again.)
                await self._own(project, plugin_id)
                effect.still()
                await self.workbench.reload(plugin_id)
        return (
            f"{plugin_id} is running with its current code. Try an entry with plugin_try; after changing its code, "
            "plugin_run again."
        )

    async def _wait_dependencies(
        self, plugin_id: str, first: Callable[[], Any], states: tuple[str, ...]
    ) -> dict[str, Any]:
        """Send ``first`` and follow the plugin server's install task until it is in one of ``states``, or the wait is over.

        The wait (``DEPENDENCY_WAIT_SECONDS``) is counted from before the
        first request and holds the requests as well: each is given what is
        left of it, and one that is not answered by then ends the wait
        (with what was last known, "still under way" when nothing was),
        which is not taken for a plugin server that cannot be reached.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DEPENDENCY_WAIT_SECONDS
        under_way: dict[str, Any] = {"plugin_id": plugin_id, "state": "planning", "pending": True}

        async def within(request: Any) -> dict[str, Any] | None:
            left = deadline - loop.time()
            if left <= 0:
                request.close()
                return None
            try:
                return await asyncio.wait_for(request, timeout=left)
            except TimeoutError:
                return None
            except WorkbenchError as exc:
                if exc.code == "timeout":
                    return None
                raise

        answer = await within(first())
        if answer is None:
            return under_way
        slept = 0.0
        while answer.get("state") not in states and answer.get("pending") is not False:
            if deadline - loop.time() <= DEPENDENCY_POLL_SECONDS or slept >= DEPENDENCY_WAIT_SECONDS:
                break
            await self._sleep(DEPENDENCY_POLL_SECONDS)
            slept += DEPENDENCY_POLL_SECONDS
            polled = await within(self.workbench.dependencies(plugin_id, timeout=max(0.1, deadline - loop.time())))
            if polled is None:
                break
            answer = polled
        return answer

    async def _install_dependencies(
        self,
        commission: Any,
        plugin_id: str,
        *,
        ahead: bool = False,
        running: _Effect | None = None,
        project: str | None = None,
    ) -> str | None:
        """Have the user confirm the locked packages and the plugin server install them; None once installed.

        The plan and the install are the plugin server's
        (``plugin_lock_dependencies``): the same that the plugin manager
        shows and runs. Returns what the model is told while it is not
        done yet, or why it was not installed. ``ahead`` (dsh): planned
        and asked only, the answer kept for the call that follows.
        ``project``: whose it must still be once the user answered.
        """
        from nekopower.host.permissions import DENIED_BY_USER

        plan = await self._wait_dependencies(
            plugin_id, lambda: self.workbench.install_dependencies(plugin_id), ("awaiting_confirmation", "failed", "completed")
        )
        if plan.get("pending") is False or plan.get("state") == "completed":
            return None
        if plan.get("state") == "failed":
            if ahead:
                return None
            if plan.get("error_code") == "plugin_running":
                # The plan may have taken a while: stopped only while it is still this project's
                # plugin, and its start still allowed.
                if project is not None:
                    await self._own(project, plugin_id)
                if running is not None:
                    running.still()
                await self.workbench.stop(plugin_id)
                return f"{plugin_id} was stopped so that its Python packages can be installed: call plugin_run again."
            raise RuntimeError(
                f"its locked Python packages could not be planned: {plan.get('error_code')} {plan.get('error_detail') or ''}".strip()
            )
        if plan.get("state") != "awaiting_confirmation":
            return f"The plugin server is still working out which Python packages {plugin_id} needs: call plugin_run again shortly."
        lock = str(plan.get("lock_sha256") or "")
        line = _packages_line(plan)
        detail = {"tool": "plugin_run", "title": f"{plugin_id}: {line}"}
        decision = await self._decide(
            commission,
            ("dependencies", plugin_id, lock),
            lambda: self._permissions.ask_each_time(commission.id, PLUGIN_DEPENDENCIES, detail=detail),
            ahead=ahead,
        )
        if ahead:
            return None
        async with self._effect(commission, "plugin_dependencies", plugin_id) as effect:
            effect.rests_on(decision)
            if not decision.allow:
                said = "the user declined" if decision.reason == DENIED_BY_USER else decision.reason or "declined"
                raise RuntimeError(f"its Python packages were not installed ({said}); it cannot start without them: {line}")
            if project is not None:
                # Still this project's once the user answered: it may have been bound elsewhere meanwhile.
                await self._own(project, plugin_id)
            if running is not None:
                # Installed for a start that is still allowed.
                running.still()
            done = await self._wait_dependencies(
                plugin_id, lambda: self.workbench.install_dependencies(plugin_id, lock), ("completed", "failed")
            )
        if done.get("state") == "failed":
            raise RuntimeError(
                f"installing its Python packages failed: {done.get('error_code')} {done.get('error_detail') or ''}".strip()
            )
        if done.get("state") != "completed" and done.get("pending") is not False:
            return f"The Python packages of {plugin_id} are being installed: call plugin_run again in a while."
        return None

    async def _try(self, commission: Any, project: str, arguments: dict[str, Any]) -> str:
        from nekopower.host.plugin_runs import audited_run_entry, describe_result
        from nekopower.host.selection import find_entry

        record = await self._own(project, arguments.get("plugin_id"))
        plugin_id = str(record.get("plugin_id"))
        entry_id = str(arguments.get("entry") or "").strip()
        if not entry_id:
            raise RuntimeError("entry must be the id of one of the plugin's entries")
        if self._runner is None or self._registry is None:
            raise RuntimeError("plugin entries cannot be called here")
        if not record.get("running"):
            raise RuntimeError(f"{plugin_id} is not running: plugin_run starts it")
        _plugin, entry = find_entry(await self._registry.plugins(), plugin_id, entry_id)
        if entry is None:
            raise RuntimeError(f"{plugin_id} has no entry {entry_id!r} that can be called")
        decision = await self._clear_try(commission, plugin_id, entry_id, ahead=False)
        if not decision.allow:
            raise RuntimeError(f"not called: {decision.reason or 'declined'}")
        given = arguments.get("arguments")
        try:
            # Looked at again once the user answered: it may have been bound elsewhere meanwhile.
            await self._own(project, plugin_id)
            outcome = await audited_run_entry(
                self._ledger, self._runner,
                commission_id=commission.id,
                plugin_id=plugin_id,
                entry_id=entry_id,
                args=given if isinstance(given, dict) else {},
                lanlan_name=getattr(commission, "lanlan_name", None),
                conversation_id=getattr(commission, "conversation_id", None),
                latest_user_request=getattr(commission, "user_text", "") or "",
                # As the gateway's call: not sent once the approval it rests on is over (the run it
                # was given for ended, the settings were tightened), however it was asked.
                still_wanted=lambda: self._permissions.grant_active(decision.grant_id),
            )
        finally:
            self._permissions.release_grant(decision.grant_id)
        return _cut(describe_result(entry, outcome, lang=getattr(commission, "lang", None)))
