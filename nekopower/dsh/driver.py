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

"""``DshRuntime``: task agent sessions that run in dsh, driven over ACP.

It is the driver of any ACP agent (``nekopower.acp.driver.AcpRuntime``),
with the steps dsh takes in its own way: what a process is started with
(its profile and permission guard), the guard's checks, the model endpoint
it is given (``forward.py``) and the slots that tell its sessions' model
requests apart. What a host can count on, and where dsh makes it differ:

* **One dsh process holds many sessions**, as the built-in runtime's child
  does. It is started by the first ``start``, never earlier, and ended when
  all its sessions have been idle for a while, which closes them
  (``ended`` / ``closed``); a session started again later resumes.
* **A session's dsh session id is not the host's.** dsh makes its own; the
  driver keeps the pair in the session directory (``SESSION_FILE``) and
  resumes from it.
* **Text cannot be put into a turn that is under way.** ACP takes one
  prompt at a time. ``steer`` and ``follow_up`` both wait for the turn to
  end and are then sent as the next one, without an ``ended`` in between;
  ``ended`` comes when nothing is left, with ``inputs`` counting every text
  taken.
* **Text arrives a reply at a time**, not in increments: one ``text`` event
  per reply. Tool calls have a start and an end and no progress in between.
* **Permissions are decided by the host**: dsh asks before every call of a
  tool but a few that need none (``profile.py``), and the answer is the
  host's ``decide_permission``. For dsh's file and command tools the
  request is classified as in the built-in runtime. Two kinds of request
  only this driver makes (``nekopower.runtime.host``): ``gateway`` for a
  tool of the host's gateway, asked before the call because dsh ends such
  a call after a minute, and ``other`` for a tool the driver does not know
  (one a dsh plugin brought).
* **What the host tells a session** (``TaskAgentSpec.instructions``, and
  that the language to write to the user in is named by each commission's
  opening message) is the head of the session's first message; dsh
  has one system prompt for all its sessions. A session takes several
  commissions, one after the other, and is resumed for each: what it was
  told at first is in dsh's record of it and is not told again, as a
  session of the built-in runtime keeps the system prompt it was opened
  with. What a commission is, is the message that opens it, here as there.
* **dsh sums a conversation up on its own and does not say so.** So
  nothing is put together anew after a summary, and nothing is kept from
  one: what the session was told at first and the message that opened the
  commission under way may go into the summary with the rest (``prompt``
  takes ``opening`` and makes nothing of it), and a group of built-in
  tools the gateway handed over before a summary is not handed over anew
  (dsh names no count of summaries with its calls).
* A model endpoint that refuses a request as too long and states its window
  is reported (``model_capability``), for the sessions the host starts
  later; the session itself stays in its dsh process, which was started
  for the window it has.
* ``usage`` reports what the model endpoint reported for each request, and
  how long the request took as the forwarder saw it (``forward.py``).
* ``TaskAgentSpec.goal``, ``limits``, ``image_retention`` and
  ``image_pools`` have no counterpart in dsh and are not applied.

A session whose model cannot be served (``forward.unsupported_reason``), a dsh that
is not installed, a process that does not come up or whose permission guard
did not load: each is a rejected ``start`` (an ``error`` event), as with the
built-in runtime, and the host decides what to do about it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from nekopower.acp import driver as acp
from nekopower.acp.connection import AcpConnection, AcpError
from nekopower.acp.driver import AcpRuntime, LaunchPlan, Timeouts, _numbers_of as _numbers_of
from nekopower.dsh import profile
from nekopower.dsh.endpoint import LocalEndpoint, PluginCommand
from nekopower.dsh.forward import ModelForwarder, Took, unsupported_reason
from nekopower.dsh.host_tools import HostTools
from nekopower.dsh.profile import SESSION_FILE as SESSION_FILE, DshLaunch as DshLaunch, DshUnavailable, Shape
from nekopower.runtime import protocol
from nekopower import TASK_CONTROL_TOOLS
from nekopower.runtime.host import HostBridge
from nekopower.runtime.permissions import GATEWAY_CALL_CATEGORY, HOST_TOOL_CALL_CATEGORY
from nekopower.runtime.protocol import EventSink
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

# The smallest window a session is managed for; ``protocol.ModelConfig`` takes no less.
_MIN_CONTEXT_WINDOW = protocol.MIN_CONTEXT_WINDOW
_INVALID_PARAMS = -32602
# How long ``shutdown`` lets sessions on their way in finish starting before it gives them up.
_SHUTDOWN_OPENING_WAIT_SECONDS = 5.0
_ALLOW = {"outcome": {"outcome": "selected", "optionId": "allow-once"}}
_REJECT = {"outcome": {"outcome": "selected", "optionId": "reject-once"}}
_CANCELLED = {"outcome": {"outcome": "cancelled"}}


# Returns where dsh is installed; raises ``DshUnavailable`` when it is not. Blocking.
LaunchProvider = Callable[[], DshLaunch]


@dataclass(slots=True, kw_only=True)
class _Process(acp.AcpProcess):
    """One dsh process and the sessions it holds. Its key is the shape it was started for."""

    home: Path
    # What this process sends as the key of its model requests.
    token: str
    free_slots: list[int]
    # What it was started with, which it keeps whatever is changed since (``profile.plugin_state``).
    plugins: tuple[profile.PluginState, ...] = ()
    registry: Path | None = None
    # dsh presents tools as it was made to: the groups for the devices are served from the first turn on.
    native_device_schemas: bool = False
    # Nothing runs in it but dsh's own and plugins the user confirmed: the host may let it do more than
    # work on the files of a session's directory (``profile.has_only_confirmed_plugins``).
    vouched_for: bool = False
    guard_ready: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def shape(self) -> Shape:
        return self.key  # type: ignore[return-value]

    @property
    def by_dsh_id(self) -> dict[str, "_Session"]:
        """dsh session id -> session."""
        return self.by_agent_id  # type: ignore[return-value]


class _Given(acp._Given):
    """A text a session was given, and which one it is, counted from 1 in the order they were given."""

    device_instruction: Literal["opening", "user"] | None = None


@dataclass(slots=True)
class _Session(acp.AcpSession):
    slot: int = -1
    # Whether it is offered the subagent tool, which its first message then tells of.
    subagents: bool = False
    execution_receipts: dict[str, str | None] = field(default_factory=dict)
    finished_sources: dict[str, str] = field(default_factory=dict)
    kept_calls: set[str] = field(default_factory=set)
    job_origins: dict[str, str] = field(default_factory=dict)
    listed_jobs: dict[str, list[str]] = field(default_factory=dict)
    audit_writes: set[asyncio.Task] = field(default_factory=set)
    # The windows its model endpoint stated that the host was told of.
    windows_told: set[int] = field(default_factory=set)
    # The next reply is the endpoint's own word after a closing report
    # (``forward.py``), not something the task agent said.
    local_reply_due: bool = False
    # Most recent unanswered input asking for each of the two device groups.
    device_intents: dict[str, int] = field(default_factory=dict)
    registered_device_groups: frozenset[str] | None = None
    # The focus established by accepted user instructions, if any.
    device_browser_context: bool | None = None
    device_browser_track: str | None = None
    device_focus_input: int = 0
    # Inputs of the last completed ACP prompt that received a real model reply.
    device_completed_input: int = 0
    device_local_reply_turn: int = -1
    visible_devices: list[str] | None = None
    device_epoch: int = 0
    device_refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def dsh_id(self) -> str:
        """The id dsh knows the session by."""
        return self.agent_id

    @dsh_id.setter
    def dsh_id(self, value: str) -> None:
        self.agent_id = value


def shape_of(model: protocol.ModelConfig) -> Shape:
    from nekopower.runtime.context import compact_ratio

    return Shape(
        context_window=model.context_window,
        max_output_tokens=model.max_output_tokens,
        supports_images=model.supports_images,
        compact_ratio=round(compact_ratio(model.context_window, model.compact_at), 4),
    )


def _shape_tag(shape: Shape) -> str:
    text = f"{shape.context_window}:{shape.max_output_tokens}:{int(shape.supports_images)}:{shape.compact_ratio}"
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:8]


def _read_session_file(session_dir: str) -> dict[str, Any] | None:
    """Blocking: return what the session file says, or None."""
    try:
        data = json.loads(Path(session_dir, SESSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_session_file(
    session_dir: str,
    dsh_id: str,
    workdir: str,
    *,
    slot: int = -1,
    briefed: bool = False,
    previous: tuple[str, ...] = (),
    reported: dict[str, Any] | None = None,
    wanted: Callable[[], bool] = lambda: True,
) -> None:
    """Blocking: note which dsh session belongs to a session directory.

    ``slot`` is the slot its model requests were last made under; see
    ``DshRuntime._seat`` for why a resumed session is given it again.

    ``briefed`` says that dsh took the session's first message, the one
    that carries what the host tells the commission: a session resumed
    without it is told again. ``previous`` are dsh sessions the directory
    had before this one, which dsh could not resume; they are kept so that
    what dsh may still hold of them is removed with the rest
    (``DshInstallation.forget_session``). ``reported`` is what its
    commission reported done and is told once the rest is
    (``AcpSession.reported``). Not put in the place of the one there once it
    is no longer ``wanted``: the session may have been taken up since.
    """
    from config.nekopower_settings import DSH_VERSION

    directory = Path(session_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # Its own: one that was given up on may still be at it (``AcpRuntime._note_last``).
    temporary = directory / f"{SESSION_FILE}.{uuid.uuid4().hex}.tmp"
    note = {
        "session": dsh_id,
        "workdir": workdir,
        "version": DSH_VERSION,
        "slot": slot,
        "briefed": briefed,
        "previous": list(previous),
        **({"reported": reported} if reported is not None else {}),
    }
    try:
        temporary.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
        if wanted():
            os.replace(temporary, directory / SESSION_FILE)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def _gone(error: AcpError) -> bool:
    """Whether dsh's refusal to resume a session says that it has no such session.

    That is one of its refusals of the parameters (the others: the session
    is active already, its working directory is another). Anything else, an
    error inside dsh or a service it cannot reach, says nothing about the
    session, which may well be there.
    """
    return error.code == _INVALID_PARAMS and "not resumable" in error.detail


def _well_formed(name: str, arguments: Any) -> bool:
    """Whether a call of one of dsh's file or shell tools says what it is about to touch.

    dsh would refuse one that does not; should it not, nothing would tell
    what the call reads, writes or runs, and it is not for the host to
    guess that it stays inside the working directory.
    """
    if not isinstance(arguments, dict):
        return False
    if name in ("pwsh", "bash"):
        command, directory = arguments.get("command"), arguments.get("workdir")
        return isinstance(command, str) and bool(command.strip()) and (directory is None or isinstance(directory, str))
    if name in ("glob", "grep"):
        # Without a path they search the working directory.
        path = arguments.get("path")
        return path is None or isinstance(path, str)
    path = arguments.get("file_path")
    return isinstance(path, str) and bool(path.strip())


class DshRuntime(AcpRuntime):
    """``AgentRuntime`` whose sessions live in dsh processes."""

    Unavailable = DshUnavailable
    _session_type = _Session
    _given_type = _Given

    def __init__(
        self,
        on_event: EventSink,
        host: HostBridge | None = None,
        *,
        launch: LaunchProvider,
        idle_exit_seconds: float | None = None,
        environment: Mapping[str, str] | None = None,
        model_transport: Any = None,
        plugin_command: PluginCommand | None = None,
    ) -> None:
        self._model_transport = model_transport
        self._plugin_command = plugin_command
        super().__init__(
            on_event, host, name="dsh", launch=launch, idle_exit_seconds=idle_exit_seconds, environment=environment,
        )

    def _build_services(self) -> None:
        from config.prompts.prompts_nekopower_dsh import HOST_TOOL_PREFIX

        self._tools = HostTools(self._host, in_flight=self.call_in_flight)
        self._forwarder = ModelForwarder(
            self._on_usage,
            report_tool=f"{HOST_TOOL_PREFIX}report",
            transport=self._model_transport,
            on_local_reply=self._on_local_reply,
            on_window=self._on_window,
        )
        self._endpoint = LocalEndpoint(
            forwarder=self._forwarder, tools=self._tools, device_view=self._device_view,
            retained_output=self._retained_output, plugin_command=self._plugin_command,
        )

    # -- state ------------------------------------------------------------

    @property
    def running_plugins(self) -> list[tuple[profile.PluginState, ...]]:
        """The plugins each dsh process that takes sessions was started with."""
        return [process.plugins for process in self._processes.values() if not process.retiring]

    @property
    def endpoint(self) -> LocalEndpoint:
        return self._endpoint

    # -- what is read of the settings -------------------------------------

    def _timeouts(self) -> Timeouts:
        from config.nekopower_settings import (
            DSH_CLOSE_SECONDS,
            DSH_IDLE_EXIT_SECONDS,
            DSH_READY_SECONDS,
            DSH_REQUEST_SECONDS,
            DSH_STDERR_LINES_KEPT,
        )

        return Timeouts(
            ready=DSH_READY_SECONDS, request=DSH_REQUEST_SECONDS, close=DSH_CLOSE_SECONDS,
            idle_exit=DSH_IDLE_EXIT_SECONDS, stderr_lines_kept=DSH_STDERR_LINES_KEPT,
        )

    def _shutdown_opening_wait(self) -> float:
        return _SHUTDOWN_OPENING_WAIT_SECONDS

    # -- events -----------------------------------------------------------

    def _on_usage(self, session_id: str, metadata: dict[str, Any], took: Took) -> None:
        from nekopower.runtime.model import usage_from_metadata

        session = self._sessions.get(session_id)
        if session is None:
            return
        usage = usage_from_metadata(metadata)
        prompt_tokens = usage.input + usage.cache_read + usage.cache_write
        if not (prompt_tokens or usage.output):
            return
        self._emit(
            session,
            protocol.UsageEvent(
                session_id=session.id,
                input=usage.input,
                output=usage.output,
                cache_read=usage.cache_read,
                cache_write=usage.cache_write,
                reasoning=usage.reasoning,
                total_tokens=usage.total_tokens,
                context_tokens=prompt_tokens + usage.output,
                context_window=session.spec.model.context_window,
                duration_ms=took.duration_ms,
                first_output_ms=took.first_output_ms,
                model=session.spec.model.model,
            ),
        )

    def _on_local_reply(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.local_reply_due = True
            # This turn cannot confirm new input. Earlier model replies still count.
            session.device_local_reply_turn = session.turns

    def _on_window(self, session_id: str, model: Any, tokens: int, said: str) -> None:
        """A session's model endpoint refused a request as too long and stated its window.

        Told to the host when the window is smaller than the one the
        session was started with, once for each number: the host starts
        sessions for this model with that window from then on. This
        session stays in its dsh process, which was started for the window
        it has and sums the conversation up as dsh does.

        ``model`` is the one the refused request went to. A request can
        outlast its session (one that did not close in time is forgotten,
        its requests are not called off), and under the id there may be
        another session by then, with another model: what that endpoint
        said of its window is not about this one's, and the host would put
        it down for the wrong model.
        """
        session = self._sessions.get(session_id)
        if session is None:
            return
        asked = session.spec.model
        if (getattr(model, "base_url", None), getattr(model, "model", None)) != (asked.base_url, asked.model):
            return
        stated = max(int(tokens), _MIN_CONTEXT_WINDOW)
        if stated >= session.spec.model.context_window or stated in session.windows_told:
            return
        session.windows_told.add(stated)
        self._emit(
            session,
            protocol.ModelCapabilityEvent(session_id=session.id, context_window=stated, reason=said[:300]),
        )

    # -- processes --------------------------------------------------------

    async def prepare(self, model: protocol.ModelConfig) -> None:
        """Make dsh ready for a session with this model; raises ``DshUnavailable`` when it cannot be.

        Brings the dsh process up, if none is running that fits, and
        confirms that it loaded the permission guard. For a host that wants
        to know whether dsh can take a commission before it gives it one; a
        ``start`` does the same and reports a failure as an ``error`` event.
        """
        if self._shutdowns:
            raise DshUnavailable("the runtime is shutting down")
        reason = unsupported_reason(model)
        if reason is not None:
            raise DshUnavailable(reason)
        await self._ensure_process(shape_of(model))

    def supports_device_schemas(self, model: protocol.ModelConfig) -> bool:
        """Whether the prepared process serves the explicitly verified ACP tool route."""
        process = self._processes.get(shape_of(model))
        return bool(process and process.native_device_schemas and not process.retiring and process.connection.alive)

    async def _device_view(
        self, token: str, dsh_id: str, epoch: int, refresh: bool, idle_cycle: bool = False,
        shown: tuple[str, ...] = (), same_turn: bool = False, registered: tuple[str, ...] | None = None,
    ) -> list[str] | None:
        """Refresh just this process's registered commission devices after a successful summary."""
        from nekopower.runtime.tools.gateway import GatewayClient

        process = next((p for p in self._processes.values() if p.token == token), None)
        if process is None or process.retiring or not process.native_device_schemas:
            return None
        session = process.by_dsh_id.get(dsh_id)
        if session is None or session.spec.gateway is None:
            return None
        gateway = session.spec.gateway

        def still_current() -> bool:
            return (not process.retiring and session.closing is None and self._sessions.get(session.id) is session
                    and process.by_dsh_id.get(dsh_id) is session)

        # A timed-out local lookup may still be finishing when dsh retries.
        async with session.device_refresh_lock:
            if not still_current():
                return None
            if epoch < session.device_epoch or (epoch > session.device_epoch and not refresh):
                return session.visible_devices
            # A pre-step summary runs after input admission but before that input
            # reaches a model. Only an ordinary successful reply proves exposure.
            delivered = session.device_completed_input
            if same_turn and session.device_local_reply_turn != session.turns:
                delivered = session.taken
            if registered is not None and session.registered_device_groups is None:
                session.registered_device_groups = frozenset(registered)
            eligible = session.registered_device_groups
            for group, input_number in tuple(session.device_intents.items()):
                if (eligible is not None and group not in eligible) or (input_number <= delivered and group in shown):
                    del session.device_intents[group]
            wanted = tuple(session.device_intents)
            if not refresh and not wanted and epoch == session.device_epoch:
                return session.visible_devices
            client = GatewayClient(gateway.url, gateway.token)
            try:
                await client.list_tools(compactions=epoch, wanted=wanted, idle_device_cycle=idle_cycle)
            finally:
                await client.aclose()
            # A close, process exit or a replacement commission can finish while
            # the loopback lookup is in flight. Only the live owner can report.
            if not still_current():
                return None
            session.visible_devices = sorted(client.commission_tools)
            if epoch > session.device_epoch:
                session.device_epoch = epoch
                # Several successful summaries can coalesce before this lookup.
                # A process-local epoch is not the session's lifetime count.
                self._emit(session, protocol.CompactedEvent(session_id=session.id, count=None, tokens_before=None))
            return session.visible_devices

    def _process_key(self, spec: protocol.TaskAgentSpec) -> Hashable:
        return shape_of(spec.model)

    async def _stale(self, process: acp.AcpProcess) -> bool:
        # Nobody is in it: the plugins may have been changed since it was started.
        return await self._has_other_plugins(process)  # type: ignore[arg-type]

    @staticmethod
    async def _has_other_plugins(process: _Process) -> bool:
        """Whether a dsh started now would be given other plugins than this process was."""
        return process.plugins != await asyncio.to_thread(profile.plugin_state, process.home, process.registry)

    async def _plan_launch(self, key: Hashable) -> LaunchPlan:
        from config.nekopower_settings import DSH_SESSION_SLOTS

        shape: Shape = key  # type: ignore[assignment]
        launch = await asyncio.to_thread(self._launch)
        await self._endpoint.start()
        model_url = self._endpoint.model_url

        def prepare() -> tuple[Path, Path, tuple[profile.PluginState, ...], bool]:
            patch = profile.build_patch(
                shape=shape, endpoint=model_url, slots=DSH_SESSION_SLOTS, home=launch.home,
                managed_execution="native_execution_action" in self._host.capabilities,
            )
            return (
                profile.write_profile(launch.home, patch, tag=_shape_tag(shape)),
                profile.start_directory(launch.home),
                profile.plugin_state(launch.home, launch.registry),
                # dsh makes its profile when it has none: there is nothing in it yet.
                not profile.profile_dir(launch.home).exists()
                or profile.has_only_confirmed_plugins(launch.home, launch.registry),
            )

        patch_path, start_directory, plugins, vouched_for = await asyncio.to_thread(prepare)
        token = self._endpoint.issue_process_token()
        base = self._environment if self._environment is not None else os.environ
        environment = profile.child_environment(
            base, home=launch.home, token=token, path=launch.path, extra=self._endpoint.plugin_variables(token)
        )
        return LaunchPlan(
            argv=profile.launch_arguments(launch.executable, patch_path, launch.leading),
            cwd=str(start_directory),
            env=environment,
            extra={"launch": launch, "token": token, "plugins": plugins, "vouched_for": vouched_for,
                   "slots": DSH_SESSION_SLOTS},
        )

    def _make_process(self, key: Hashable, connection: AcpConnection, plan: LaunchPlan) -> _Process:
        launch = plan.extra["launch"]
        return _Process(
            key=key,
            connection=connection,
            home=launch.home,
            token=plan.extra["token"],
            free_slots=list(range(plan.extra["slots"])),
            plugins=plan.extra["plugins"],
            registry=launch.registry,
        )

    def _release_process(self, process: acp.AcpProcess) -> None:
        self._endpoint.revoke_process_token(process.token)  # type: ignore[attr-defined]

    async def _accept_agent(self, process: acp.AcpProcess, answer: Any, plan: LaunchPlan) -> None:
        from config.nekopower_settings import DSH_GUARD_READY_SECONDS

        assert isinstance(process, _Process)
        launch = plan.extra["launch"]
        capabilities = answer.get("agentCapabilities") if isinstance(answer, dict) else None
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        sessions = capabilities.get("sessionCapabilities")
        if not isinstance(sessions, dict) or "resume" not in sessions or "close" not in sessions:
            raise DshUnavailable("this DSH cannot resume or close sessions over ACP")
        if not (capabilities.get("mcpCapabilities") or {}).get("http"):
            raise DshUnavailable("this DSH cannot reach the host's tools over HTTP")
        try:
            await asyncio.wait_for(process.guard_ready.wait(), DSH_GUARD_READY_SECONDS)
        except asyncio.TimeoutError as exc:
            # Without it dsh's tools would act without asking: not used at all.
            raise DshUnavailable("DSH did not load the permission guard") from exc
        from config.nekopower_settings import FIRST_TURN_DEVICE_TOOLS

        if FIRST_TURN_DEVICE_TOOLS or {"native_execution_action", "decide_permission"}.intersection(self._host.capabilities):
            # What was there before it started and what is there now: a
            # change in between tells nothing of what it has loaded.
            process.vouched_for = plan.extra["vouched_for"] and await asyncio.to_thread(
                profile.has_only_confirmed_plugins, launch.home, launch.registry
            )
            # Stricter: a plugin the user confirmed may present tools its own way all the same.
            process.native_device_schemas = (
                process.native_device_schemas
                and FIRST_TURN_DEVICE_TOOLS
                and await asyncio.to_thread(profile.uses_stock_tool_presentation, launch.home)
            )
        else:
            process.native_device_schemas = False

    def _on_stderr(self, process: acp.AcpProcess, line: str) -> None:
        assert isinstance(process, _Process)
        if profile.GUARD_READY in line:
            if not process.guard_ready.is_set():
                process.native_device_schemas = profile.DEVICE_VIEW_READY in line
                process.guard_ready.set()
        else:
            logger.debug("dsh: %s", line[:500])

    # -- dsh speaks -------------------------------------------------------

    @staticmethod
    def _public_name(name: str) -> str:
        """Return a tool's name as the built-in runtime knows it."""
        from config.prompts.prompts_nekopower_dsh import HOST_TOOL_PREFIX

        for prefix in (HOST_TOOL_PREFIX, f"mcp__{profile.GATEWAY_SERVICE}__"):
            if name.startswith(prefix):
                return name[len(prefix) :]
        return name

    def _call_told(self, session: acp.AcpSession, call_id: str) -> tuple[str, Any]:
        name, arguments = session.tool_calls[call_id]
        return self._public_name(name), arguments

    def _on_update(self, session: acp.AcpSession, update: dict[str, Any]) -> None:
        from config.prompts.prompts_nekopower_dsh import DSH_AFTER_REPORT_REPLY

        assert isinstance(session, _Session)
        kind = update.get("sessionUpdate")
        if kind == "tool_call":
            self._heard(session, acts=True)
        if kind == "agent_message_chunk":
            content = update.get("content")
            text = str(content.get("text") or "") if isinstance(content, dict) and content.get("type") == "text" else ""
            if not text:
                return
            if session.local_reply_due:
                session.local_reply_due = False
                if text == DSH_AFTER_REPORT_REPLY:
                    # Put into dsh's record so that its turn ends; the built-in
                    # runtime ends a run at a closing report without a word.
                    return
            message_id = str(update.get("messageId") or "")
            same_reply = bool(message_id) and message_id == session.last_message_id
            session.last_text = session.last_text + text if same_reply else text
            session.last_message_id = message_id
            # Replies arrive whole; a blank line keeps two of them apart where
            # the host joins the increments of a run.
            delta = text if same_reply or not session.spoke else f"\n\n{text}"
            session.spoke = True
            self._emit(session, protocol.TextEvent(session_id=session.id, delta=delta))
        elif kind == "tool_call":
            call_id = str(update.get("toolCallId") or "")
            name = str(update.get("title") or "")
            arguments = update.get("rawInput")
            session.tool_calls[call_id] = (name, arguments)
            if session.in_turn:
                session.prompt_calls.add(call_id)
            self._emit(
                session,
                protocol.ToolStartEvent(
                    session_id=session.id,
                    tool_call_id=call_id,
                    tool_name=self._public_name(name),
                    args=arguments if isinstance(arguments, dict) else {"input": arguments},
                ),
            )
        elif kind == "tool_call_update":
            status = update.get("status")
            if status not in ("completed", "failed"):
                return
            call_id = str(update.get("toolCallId") or "")
            # Over: nothing is asked about it any more, and what it was
            # called with (a whole file, for a write) need not be kept.
            session.prompt_calls.discard(call_id)
            session.carried_out.discard(call_id)
            name = session.tool_calls.pop(call_id, ("", None))[0]
            from nekopower.runtime.execution import JOB_TOOLS

            requested = call_id in session.execution_receipts
            receipt = session.execution_receipts.pop(call_id, None)
            session.listed_jobs.pop(call_id, None)
            finished = session.finished_sources.pop(call_id, None)
            kept = call_id in session.kept_calls
            session.kept_calls.discard(call_id)
            outcome = None
            if receipt is not None:
                # The source guard never confirmed delivery (native refusal or a stopped call).
                outcome = {"phase": "finish", "receipt": receipt, "status": "cancelled"}
            elif finished and not kept:
                outcome = {"phase": "release", "receipt": finished}
            elif (not requested and status == "failed" and name in (*profile.GATED_TOOLS, *JOB_TOOLS)
                  and "native_execution_action" in self._host.capabilities):
                # Rejected by dsh before it even asked ACP. ACP reports only failure.
                outcome = {"phase": "native_failure", "tool": name}
            callback = "native_execution_action"
            offer = self._tools.offer(session.id)
            if offer:
                offer.preparing_fetches.pop(call_id, None)
            prepared = offer.prepared_fetches.pop(call_id, None) if offer else None
            if prepared is not None:
                callback = "execution_action"
                outcome = {"phase": "finish", "receipt": prepared[1], "status": "cancelled"}
            if outcome is not None:
                async def close_record():
                    from config.nekopower_settings import DSH_CLOSE_SECONDS

                    try:
                        await asyncio.wait_for(self._host.call(session.id, callback, outcome), DSH_CLOSE_SECONDS)
                    except Exception as exc:  # The native effect has already happened.
                        logger.warning("closing a dsh action record failed (%s)", type(exc).__name__)

                write = asyncio.create_task(close_record())
                session.audit_writes.add(write)
                write.add_done_callback(session.audit_writes.discard)
            parts = []
            for item in update.get("content") or []:
                inner = item.get("content") if isinstance(item, dict) else None
                if isinstance(inner, dict) and inner.get("type") == "text":
                    parts.append(str(inner.get("text") or ""))
            self._emit(
                session,
                protocol.ToolEndEvent(
                    session_id=session.id,
                    tool_call_id=call_id,
                    tool_name=self._public_name(name),
                    is_error=status == "failed",
                    text="\n".join(parts),
                ),
            )

    async def _retained_output(self, token: str, request: dict[str, Any]) -> dict[str, Any]:
        from nekopower.runtime.tools.base import ToolError
        from nekopower.runtime.tools.protected_outputs import OUTPUT_SCOPE, OutputScope

        process = next((p for p in self._processes.values() if p.token == token), None)
        if not isinstance(request.get("session"), str) or not isinstance(request.get("call"), str):
            raise ValueError()
        session = process.by_dsh_id.get(request["session"]) if process else None
        if not session or session.closing or session.aborting:
            raise ValueError()
        offer = self._tools.offer(session.id)
        call_id = request.get("call")
        if not offer or not offer.output_context or call_id not in session.tool_calls:
            raise ValueError()
        context = offer.output_context
        spill = context.spill
        tool, args = session.tool_calls[call_id]
        if request.get("action") == "fetch":
            from config.prompts.prompts_nekopower_dsh import HOST_TOOL_PREFIX

            if tool != HOST_TOOL_PREFIX + "web_fetch" or not isinstance(args, dict):
                raise ValueError()
            return await self._tools.fetch(session.id, call_id, args, offer)
        receipt = session.execution_receipts.get(call_id) or session.finished_sources.get(call_id)
        if not receipt or not isinstance(args, dict):
            raise ValueError()
        action = request.get("action")
        if action == "save_job":
            # Unacknowledged batches can outlive the read that collected them.
            # Keep them under the job's command source, as with its native ring.
            if tool != "job_output" or not session.execution_receipts.get(call_id):
                raise ValueError()
            receipt = session.job_origins.get(str(args.get("job_id", "")).strip())
            if not receipt:
                raise ValueError()
        output_scope = OutputScope(receipt)
        binding = OUTPUT_SCOPE.set(output_scope)
        try:
            if action == "list" and tool == "job_list":
                return {"ids": session.listed_jobs.get(call_id, [])}
            if action == "job" and tool in {"bash", "pwsh"}:
                job_id = request.get("text")
                if not isinstance(job_id, str) or not job_id or len(job_id) > 192:
                    raise ValueError()
                session.job_origins[job_id] = receipt
                session.kept_calls.add(call_id)
                return {}
            if action in {"save", "save_job"}:
                content = request.get("text")
                prefix = None
                if action == "save_job":
                    if not isinstance(content, dict):
                        raise ValueError()
                    prior = content.get("prefix")
                    if prior is not None:
                        prefix = spill.protected.get(Path(prior)) if isinstance(prior, str) else None
                        if prefix is None or prefix.origin != receipt:
                            raise ValueError()
                    content = content.get("delta")
                if not isinstance(content, str):
                    raise ValueError()
                path = await asyncio.to_thread(spill.save, tool, content)
                if path is not None and prefix is not None:
                    spill.protected[path].prepend(prefix)
                if path is None:
                    raise OSError()
                if action == "save":
                    session.kept_calls.add(call_id)
                return {"path": str(path)}
            if action != "read" or tool not in offer.readers or not session.execution_receipts.get(call_id):
                raise ValueError()
            path = context.resolve(str(args.get("file_path") or args.get("path") or "."))
            output = spill.protected.get(path)
            if output is None:
                return {}
            try:
                result = await offer.readers[tool].execute(call_id, args)
            except ToolError as exc:
                return {"error": str(exc)}
            return {"text": result.text}
        finally:
            if output_scope.retained and action != "save_job":
                session.kept_calls.add(call_id)
            OUTPUT_SCOPE.reset(binding)

    async def _on_request(self, process: Any, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method != "session/request_permission":
            raise AcpError(-32601, f"{method} is not supported")
        session = process.by_dsh_id.get(str(params.get("sessionId") or ""))
        call = params.get("toolCall")
        call_id = str(call.get("toolCallId") or "") if isinstance(call, dict) else ""
        options = params.get("options")
        offered = {
            (option.get("optionId"), option.get("kind"))
            for option in options if isinstance(option, dict)
            and isinstance(option.get("optionId"), str) and isinstance(option.get("kind"), str)
        } if isinstance(options, list) else set()
        if (session and ("allow-once", "allow_once") in offered and call_id.startswith("nekopower-exec/")
                and call_id not in session.tool_calls and "native_execution_action" in self._host.capabilities):
            _, phase, original = call_id.split("/", 2) if call_id.count("/") >= 2 else ("", "", "")
            receipt = session.execution_receipts.get(original)
            if not receipt or original not in session.tool_calls:
                return _REJECT
            if phase in ("direct", "nested"):
                if phase == "nested":
                    return _REJECT
                if session.aborting or session.closing is not None:
                    return _REJECT
                reply = await self._host.call(session.id, "native_execution_action", {"phase": "check", "receipt": receipt})
                if session.aborting or session.closing is not None or session.execution_receipts.get(original) != receipt:
                    return _REJECT
                return _ALLOW if reply.get("allow") is True else _REJECT
            if phase not in ("completed", "failed"):
                return _REJECT
            status = "cancelled" if session.aborting or session.closing is not None else phase
            session.execution_receipts[original] = None
            try:
                reply = await self._host.call(session.id, "native_execution_action", {
                    "phase": "finish", "receipt": receipt, "status": status, "retain_source": True,
                    **({"started_job": True} if session.tool_calls[original][0] in {"bash", "pwsh"}
                       and receipt in session.job_origins.values() else {}),
                })
            except Exception as exc:
                # Keep the receipt for the terminal ACP event's cancellation.
                if original in session.tool_calls:
                    session.execution_receipts[original] = receipt
                logger.warning("finishing a dsh action failed (%s)", type(exc).__name__)
                return _REJECT
            if status == "cancelled":
                return _REJECT
            if session.aborting or session.closing is not None:
                # A stop during the host write abandons even an already
                # closed source. ACP need not send another terminal update.
                await self._host.call(session.id, "native_execution_action", {"phase": "release", "receipt": receipt})
                session.kept_calls.discard(original)
                return _REJECT
            if reply.get("allow") is True:
                session.finished_sources[original] = receipt
                return _ALLOW
            return _REJECT
        control_check = call_id.startswith(profile.CONTROL_CHECK_PREFIX)
        if control_check:
            # The native tool's own approval uses the original ID and policy.
            # Never accept a real tool call that occupies the reserved namespace.
            if session is None or call_id in session.tool_calls:
                return _CANCELLED
            call_id = call_id[len(profile.CONTROL_CHECK_PREFIX):]
        if ("allow-once", "allow_once") not in offered or session is None or call_id not in session.tool_calls:
            # ACP may narrow the offered choices. A host loan cannot add one.
            return _REJECT if ("reject-once", "reject_once") in offered else _CANCELLED
        task = asyncio.current_task()
        assert task is not None
        session.asks.add(task)
        try:
            if control_check:
                name, arguments = session.tool_calls[call_id]
                if name not in TASK_CONTROL_TOOLS:
                    return _REJECT
                # ACP represents every prompt as user text. A framed peer message must
                # not establish or change a goal on the strength of that transport role.
                eligible = True
                if name in {"create_goal", "update_goal"}:
                    # Between host prompts, dsh may run its own goal round. Its goal
                    # tool validates the exact goal, revision and round on execution.
                    terminal = name == "update_goal" and isinstance(arguments, dict) and arguments.get("action") in ("complete", "blocked")
                    eligible = session.spec.top_level and (session.human_in_turn if session.in_turn else terminal)
                if "task_control_begin" not in self._host.capabilities:
                    return _ALLOW if eligible else _REJECT
                payload = {"tool": name, "call_id": call_id}
                if not eligible:
                    payload["refused"] = True
                reply = await self._host.call(session.id, "task_control_begin", payload)
                return _ALLOW if eligible and reply.get("allow") is True else _REJECT
            return _ALLOW if await self._decide(session, *session.tool_calls[call_id], call_id=call_id) else _REJECT
        except asyncio.CancelledError:
            if session.aborting or session.closing is not None:
                # The run was stopped while the user was being asked.
                return _CANCELLED
            raise
        except Exception:  # noqa: BLE001 - a failing approver must fail closed
            logger.warning("deciding a permission for a dsh session failed", exc_info=True)
            return _REJECT
        finally:
            session.asks.discard(task)

    async def _decide(self, session: _Session, name: str, arguments: Any, *, call_id: str = "") -> bool:
        """Return whether the host allows one call of a dsh tool."""
        from nekopower.runtime.permissions import classify, default_permission_decision

        from config.prompts.prompts_nekopower_dsh import HOST_TOOL_PREFIX

        process = session.process
        given = arguments if isinstance(arguments, dict) else {}
        gateway_prefix = f"mcp__{profile.GATEWAY_SERVICE}__"
        if (name == HOST_TOOL_PREFIX + "web_fetch" and "execution_action" in self._host.capabilities
                and "native_execution_action" in self._host.capabilities):
            return await self._tools.prepare_fetch(session.id, call_id, given)
        if name in profile.GATED_TOOLS:
            if not _well_formed(name, arguments):
                return False
            # What dsh saved of this session's own long results is read like
            # a file of the working directory; another session's is not.
            readable = (profile.session_spill_dir(process.home, session.dsh_id),) if process is not None else ()
            request = classify(name, given, Path(session.spec.workdir), readable=readable)
            payload = {**request.to_json(), "default": default_permission_decision(request)}
            if process is not None and process.vouched_for:
                payload["private_route"] = True
        elif name.startswith(HOST_TOOL_PREFIX):
            # One of the host's own tools the guard asks about
            # (``profile.ASKED_HOST_TOOLS``): the host asks the user now what
            # it would ask in the call, where dsh would not wait for the answer.
            payload = {
                "tool": name[len(HOST_TOOL_PREFIX) :],
                "category": HOST_TOOL_CALL_CATEGORY,
                "arguments": given,
                "workdir": session.spec.workdir,
                "default": "allow",
            }
        elif name.startswith(gateway_prefix):
            # The gateway rules on its own tools. It is asked now, before the
            # call, and is not to ask again when the call arrives.
            payload = {
                "tool": name[len(gateway_prefix) :],
                "category": GATEWAY_CALL_CATEGORY,
                "arguments": given,
                "workdir": session.spec.workdir,
                "default": "allow",
            }
        else:
            # A tool the driver does not know: one a dsh plugin brought.
            payload = {
                "tool": name,
                "category": "other",
                "arguments": given,
                "workdir": session.spec.workdir,
                "default": "ask",
            }
        from nekopower.runtime.execution import JOB_TOOLS, resource_ref

        if name in (*profile.GATED_TOOLS, *JOB_TOOLS) and "native_execution_action" in self._host.capabilities:
            if not call_id or call_id.startswith("nekopower-exec/") or call_id in session.execution_receipts:
                return False
            session.execution_receipts[call_id] = None
            classified = classify(name, given, Path(session.spec.workdir))
            offer = self._tools.offer(session.id)
            saved = (offer.output_context.spill.protected.get(Path(classified.path))
                     if offer and offer.output_context and classified.path else None)
            if saved is not None:
                payload["category"] = "workdir_files"
            origins = [saved.origin] if saved else []
            if name == "job_list":
                origins.extend(session.job_origins.values())
            elif name in {"job_output", "job_kill"}:
                job_id = str(given.get("job_id", "")).strip()
                origins.append(session.job_origins.get(job_id, "unknown-native-job"))
            reply = await self._host.call(session.id, "native_execution_action", {
                **{key: value for key, value in payload.items() if key != "arguments"}, "phase": "begin",
                "scope_ref": await asyncio.to_thread(resource_ref, classified, given),
                "private_route": bool(process and process.vouched_for),
                **({"origins": origins} if origins else {}),
            })
            receipt = reply.get("receipt")
            if reply.get("allow") is not True or not isinstance(receipt, str) or not receipt:
                return False
            if name == "job_list":
                permitted = set(reply.get("origins", []))
                session.listed_jobs[call_id] = [job for job, origin in session.job_origins.items() if origin in permitted]
            session.execution_receipts[call_id] = receipt
            return True
        if "decide_permission" not in self._host.capabilities:
            return payload["default"] == "allow"
        reply = await self._host.call(session.id, "decide_permission", payload)
        return reply.get("allow") is True

    # -- sessions ---------------------------------------------------------

    def _forget(self, session: acp.AcpSession, *, let_go: bool = True) -> None:
        """Give back what a session held. Its dsh process is not told.

        With ``let_go`` False its slot is not given to another session:
        dsh did not confirm that it let the session go, and what that
        session may still ask of the model under the slot's name must not be
        taken for the next session's. (The requests find no route and fail.)
        """
        assert isinstance(session, _Session)
        process = session.process
        seated = isinstance(process, _Process) and session.slot >= 0
        if seated:
            self._forwarder.release(process.token, profile.slot_model(session.slot))
        super()._forget(session, let_go=let_go)
        if seated:
            if let_go and session.slot not in process.free_slots:
                process.free_slots.append(session.slot)
            session.slot = -1

    def _hold_process(self, process: acp.AcpProcess) -> None:
        # dsh goes on in the process: the slot of a session it did not let go of is held back (``_forget``).
        del process

    def _let_go_of(self, process: acp.AcpProcess) -> None:
        del process

    def _hold_back(self, session: acp.AcpSession) -> Any:
        # Its slot is given to another session only once dsh let it go; see ``_forget``.
        return session.slot  # type: ignore[attr-defined]

    def _give_back(self, process: acp.AcpProcess, held: Any) -> None:
        slot = held
        assert isinstance(process, _Process)
        if slot >= 0 and slot not in process.free_slots:
            process.free_slots.append(slot)

    def _can_close(self, process: acp.AcpProcess) -> bool:
        # Its handshake makes sure it can.
        return True

    def _can_take_up(self, process: acp.AcpProcess) -> bool:
        return True

    async def _take_up(
        self, process: acp.AcpProcess, session: acp.AcpSession, agent_id: str, servers: list[dict[str, Any]]
    ) -> Any:
        from config.nekopower_settings import DSH_REQUEST_SECONDS

        return await process.connection.request(
            "session/resume",
            {"sessionId": agent_id, "cwd": session.spec.workdir, "mcpServers": servers},
            timeout=DSH_REQUEST_SECONDS,
        )

    def _gone(self, error: AcpError) -> bool:
        return _gone(error)

    def _unsupported(self, spec: protocol.TaskAgentSpec) -> str | None:
        return unsupported_reason(spec.model)

    def _read_session_note(self, session_dir: str) -> dict[str, Any] | None:
        return _read_session_file(session_dir)

    def _seat(self, session: acp.AcpSession, process: acp.AcpProcess, known: dict[str, Any] | None) -> None:
        assert isinstance(session, _Session) and isinstance(process, _Process)
        if not process.free_slots:
            raise DshUnavailable("the DSH process holds as many sessions as it can")
        # A session that is resumed gets the slot it had, if no other session
        # has it now. dsh's record of a session names the model of its last
        # request, and should it sum the session up before the next one, it
        # asks under that name: under another session's, that request would
        # go to the other's model address, with its key, and be counted for it. (When the slot is
        # taken that can still happen, once; it takes a session resumed with
        # its context nearly full.)
        had = known.get("slot") if known is not None else None
        session.slot = had if isinstance(had, int) and had in process.free_slots else process.free_slots[0]
        process.free_slots.remove(session.slot)
        # A slot is this process's: another process has slots of the same names.
        self._forwarder.bind(process.token, profile.slot_model(session.slot), session.id, session.spec.model)

    def _open_tools(self, session: acp.AcpSession) -> list[str]:
        assert isinstance(session, _Session)
        tools = super()._open_tools(session)
        session.subagents = "subagent" in tools
        return tools

    def _mcp_servers(self, session: acp.AcpSession, tools: list[str]) -> list[dict[str, Any]]:
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

        spec = session.spec
        servers: list[dict[str, Any]] = []
        if tools:
            servers.append(
                {
                    "type": "http",
                    "name": HOST_SERVICE,
                    "url": self._endpoint.tools_url,
                    "headers": [{"name": "Authorization", "value": f"Bearer {self._endpoint.issue(session.id)}"}],
                }
            )
        if spec.gateway is not None:
            servers.append(
                {
                    "type": "http",
                    "name": profile.GATEWAY_SERVICE,
                    "url": spec.gateway.url,
                    "headers": [{"name": "Authorization", "value": f"Bearer {spec.gateway.token}"}],
                }
            )
        return servers

    async def _session_opened(self, session: acp.AcpSession, answer: Any) -> None:
        from config.nekopower_settings import DSH_REQUEST_SECONDS

        del answer
        assert isinstance(session, _Session) and session.process is not None
        # Which session a model request belongs to is told by the model name it carries.
        await session.process.connection.request(
            "session/set_config_option",
            {"sessionId": session.dsh_id, "configId": "model", "value": profile.model_option(session.slot)},
            timeout=DSH_REQUEST_SECONDS,
        )

    # -- texts ------------------------------------------------------------

    def _first_message(self, session: Any, work: str) -> str:
        from config.prompts.prompts_nekopower import USER_LANGUAGE_GUIDANCE
        from config.prompts.prompts_nekopower_dsh import DSH_FIRST_MESSAGE, DSH_SUBAGENT_SECTION
        from nekopower.runtime.prompt import strip_system_prompt_boundary

        spec = session.spec
        parts = []
        if spec.instructions:
            cleaned_instructions = (
                strip_system_prompt_boundary(spec.instructions)
                if spec.instructions_encoded
                else spec.instructions
            )
        else:
            cleaned_instructions = ""
        if cleaned_instructions:
            parts.append(cleaned_instructions)
        if session.subagents:
            # Not in the system prompt, which every session of the process shares.
            parts.append(DSH_SUBAGENT_SECTION)
        if not parts:
            return work
        # As in the built-in runtime's system prompt: the language itself is
        # named in the message that opens each commission (``work`` here, for
        # the first one), since a session's commissions need not share one.
        parts.append(USER_LANGUAGE_GUIDANCE)
        return DSH_FIRST_MESSAGE.replace("<<INSTRUCTIONS>>", "\n\n".join(parts)).replace("<<WORK>>", work)

    async def _note(self, session: Any) -> None:
        """Write the note that ties a session directory to its dsh session; one at a time, as in ``AcpRuntime._note``."""
        spec = session.spec
        # Waited for also when this is cancelled (``shutdown`` giving up a
        # start): a note written late would replace what came after it.
        async with session.note_lock:
            if session.note_over:
                return
            session.note_behind, reported = True, session.reported
            await to_thread_through_cancellation(
                _write_session_file,
                spec.session_dir,
                session.dsh_id,
                spec.workdir,
                slot=session.slot,
                briefed=session.briefed,
                previous=session.previous,
                reported=self._reported_note(session),
                wanted=lambda: not session.note_over,
            )
            session.note_behind = session.reported is not reported

    async def _note_briefed(self, session: Any) -> None:
        try:
            await self._note(session)
        except OSError:
            # Resumed, it is told once more.
            logger.warning("the note of dsh session %s could not be written", session.id, exc_info=True)

    def _mark_given(self, session: acp.AcpSession, given: acp._Given, *, human: bool, opening: bool) -> None:
        if (human or opening) and session.process and session.process.native_device_schemas and session.spec.gateway:  # type: ignore[attr-defined]
            given.device_instruction = "opening" if opening else "user"  # type: ignore[attr-defined]

    @staticmethod
    def _accept_device_inputs(
        session: _Session,
        texts: list[str],
        browser: bool | None,
        browser_track: str | None = None,
    ) -> None:
        # An abort can discard queued texts. Activate only what is handed to the ACP turn.
        track = browser_track
        for text in texts:
            if not isinstance(text, _Given) or not text.device_instruction:
                continue
            from nekopower.device_intent import (
                BUILTIN_GROUP_BROWSER,
                BUILTIN_GROUP_HEADLESS_BROWSER,
                BUILTIN_GROUPS,
                classify_device_intent_with_track,
            )

            registered = session.registered_device_groups
            browser_groups = {BUILTIN_GROUP_BROWSER, BUILTIN_GROUP_HEADLESS_BROWSER}
            registered_browser = (registered & browser_groups) if registered is not None else set()
            only_track = next(iter(registered_browser)) if len(registered_browser) == 1 else None
            if text.device_instruction == "opening":
                # The catalog, not the host's opening message, selects the initial groups.
                groups = BUILTIN_GROUPS
                _, _, opening_track = classify_device_intent_with_track(
                    text, browser_context=None, inherit_target=False
                )
                effective_opening_track = (
                    opening_track
                    if opening_track is not None and (registered is None or opening_track in registered)
                    else only_track
                )
                if effective_opening_track is not None:
                    track = effective_opening_track
                    if text.number > session.device_focus_input:
                        session.device_browser_track = effective_opening_track
            else:
                if browser is None:
                    browser = session.spec.gateway.opening_browser_context
                if browser is None and registered is not None:
                    browser = bool(registered) and registered <= browser_groups
                active_track = track if track is not None else only_track
                groups, target, next_track = classify_device_intent_with_track(
                    text, browser_context=browser, browser_track=active_track, inherit_target=False
                )
                if target is not None:
                    browser = target
                    track = next_track
                    if text.number > session.device_focus_input:
                        session.device_browser_context = target
                        session.device_browser_track = next_track
                        session.device_focus_input = text.number
            for group in groups:
                if registered is None or group in registered:
                    session.device_intents[group] = max(text.number, session.device_intents.get(group, 0))

    def _run_starting(self, session: acp.AcpSession) -> None:
        session.local_reply_due = False  # type: ignore[attr-defined]

    def _before_turn(self, session: acp.AcpSession, texts: list[str]) -> None:
        assert isinstance(session, _Session)
        self._accept_device_inputs(session, texts, session.device_browser_context, session.device_browser_track)

    def _prompt_blocks(self, session: acp.AcpSession, work: str, texts: list[str]) -> list[dict[str, Any]]:
        # Its capabilities say it takes no pictures, so none is handed to it.
        del session, texts
        return [{"type": "text", "text": work}]

    def _turn_settled(self, session: acp.AcpSession) -> None:
        assert isinstance(session, _Session)
        # An automatic goal round can start while this prompt settles.
        # Only discard the receipts of calls announced by this prompt.
        offer = self._tools.offer(session.id) if self._sessions.get(session.id) is session else None
        for call_id in session.prompt_calls:
            session.tool_calls.pop(call_id, None)
            session.carried_out.discard(call_id)
            session.execution_receipts.pop(call_id, None)
            session.finished_sources.pop(call_id, None)
            session.kept_calls.discard(call_id)
            session.listed_jobs.pop(call_id, None)
            if offer:
                offer.preparing_fetches.pop(call_id, None)
                offer.prepared_fetches.pop(call_id, None)

    def _turn_answered(self, session: acp.AcpSession, answer: Any, sent: list[int]) -> None:
        assert isinstance(session, _Session)
        stopped = isinstance(answer, dict) and str(answer.get("stopReason") or "") == "cancelled"
        if (
            not (session.aborting or stopped)
            and isinstance(answer, dict)
            and answer.get("stopReason") in ("end_turn", "max_tokens")
            and session.device_local_reply_turn != session.turns - 1
        ):
            session.device_completed_input = max([session.device_completed_input, *sent])

    async def _run_finishing(self, session: acp.AcpSession) -> None:
        assert isinstance(session, _Session)
        if session.audit_writes:
            await asyncio.gather(*session.audit_writes)

    async def _shutdown_done(self) -> None:
        await self._forwarder.aclose()
