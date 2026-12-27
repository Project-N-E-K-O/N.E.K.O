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

"""Host/runtime contracts and the registrations of the runtimes that are shipped.

The built-in runtime is always there. Any number of others may be registered
beside it, and the host tells them apart by what they can do
(``RuntimeCapabilities``), never by their names. Only this composition boundary
resolves an optional provider. What a shipped one can do is known without it
being installed, for a session on record that ran in it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Literal, Protocol

RUNTIME_BUILTIN = "builtin"
RUNTIME_DSH = "dsh"
LEGACY_SESSION_RUNTIMES = frozenset((RUNTIME_BUILTIN, RUNTIME_DSH))

# Public console and model feedback codes, independent of the runtime name.
TranscriptReason = Literal["other_runtime", "dsh"]
# What a runtime reports of the tokens its sessions use: those of every
# request, only how full the context is, or nothing.
UsageReport = Literal["full", "context", "none"]
# Which actions of a session it asks about before it takes them.
AsksBefore = Literal["every_tool", "writes_and_commands", "none"]
# Who sends its model requests: the host's own model layer, the runtime by way
# of the host's local forwarder, or the runtime on an account of its own.
ModelRoute = Literal["host", "forwarded", "own"]

# The account of a session that uses the model the user set up with the host, whichever runtime it is in: the host
# sends its model requests on (``nekopower/acp/accounts.py``). Of any other account, and of none, what the runtime
# itself does is what holds.
HOST_ACCOUNT = "host"

EventSink = Callable[[dict[str, Any]], None]
RuntimeFactory = Callable[[EventSink, Any], Any]
InstalledRuntimeFactory = Callable[[EventSink, Any, Any], Any]


@dataclass(frozen=True, slots=True)
class NativeActions:
    """Audit and grant namespaces are part of the existing permission protocol."""

    audit_kind: str
    grant_scope: str
    gated_tools: Callable[[], Collection[str]]


@dataclass(frozen=True, slots=True)
class RuntimeCapabilities:
    """What a runtime can do, which is all the host and the console go by.

    Every default is what the built-in runtime does, except
    ``has_transcript``, which each runtime answers for itself.
    """

    owns_transcript: bool = False
    counts_requests: bool = True
    per_session_model: bool = True
    compaction_is_activity: bool = False
    native_actions: NativeActions | None = None
    # Whether something was said in a session kept in that directory. A runtime
    # that owns its transcripts has to tell, or its sessions are taken for new
    # ones; for any other the host looks for the built-in runtime's record.
    # The host invokes this only on a worker.
    has_transcript: Callable[[Path], bool] | None = None
    # Only a driver that owns transcripts uses this code. Keep the shipped
    # console's legacy reason without naming future providers in UI strings.
    transcript_reason: TranscriptReason = "other_runtime"
    # A process-wide system prompt needs explicit role and retained-tool
    # reminders on the first message, independently of native action auditing.
    preset_in_message: bool = False
    # Its tools are its own: the host hears of what they do and rules on it,
    # and carries out none of it.
    native_tools: bool = False
    # A run can be interrupted softly and go on in another direction at once.
    redirect: bool = True
    # A question can be answered beside the session, with no tool and no record.
    ephemeral_ask: bool = True
    # What is said to a run at work reaches it before its next model request,
    # and not only once the run is over.
    steer_mid_turn: bool = True
    # The host may have a session summed up: an idle one, or one that goes on
    # with a model of a smaller window. It opens the session in the built-in
    # runtime for that, so only for a runtime whose records that one reads.
    host_compacts: bool = True
    # A prompt may bring pictures.
    images: bool = True
    # Its sessions are handed the host's gateway (plugins, MCP services, the devices) and told of it.
    gateway: bool = True
    # A session can be gone on with once the process that had it is gone.
    resume: bool = True
    usage: UsageReport = "full"
    # For whoever shows the runtime. The host does not rely on it.
    asks_before: AsksBefore = "every_tool"
    model_route: ModelRoute = "host"
    # It was seen at work in the host on a real computer. Of one that was not, ``asks_before`` is what its papers say.
    tried: bool = True

    def to_json(self) -> dict[str, bool | str]:
        """Return what a page shows and goes by: every flag and code, without the hooks of the host."""
        shown = {item.name: getattr(self, item.name) for item in fields(self)}
        return {name: value for name, value in shown.items() if isinstance(value, (bool, str))}


def _has_builtin_transcript(directory: Path) -> bool:
    """Whether the built-in runtime keeps a plain or archived transcript in a session directory. Blocking."""
    from nekopower.host.paths import TRANSCRIPT_NAMES

    for name in TRANSCRIPT_NAMES:
        try:
            if (directory / name).stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


BUILTIN_CAPABILITIES = RuntimeCapabilities(has_transcript=_has_builtin_transcript)
# What is known of a runtime no driver was ever registered for in this build, and
# of a session that is in none: nothing can be asked of it, and what was said in
# it is not the host's to read.
UNKNOWN_CAPABILITIES = RuntimeCapabilities(
    owns_transcript=True,
    counts_requests=False,
    per_session_model=False,
    native_tools=True,
    redirect=False,
    ephemeral_ask=False,
    steer_mid_turn=False,
    host_compacts=False,
    images=False,
    gateway=False,
    resume=False,
    usage="none",
    asks_before="none",
    model_route="own",
)


class AccountRefused(ValueError):
    """What was asked of an account cannot be done; ``code`` says why, for the page to word it."""

    def __init__(self, code: str, **more: Any) -> None:
        self.code = code
        self.more = more
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Stayed:
    """What was put aside of the sessions of an account that was removed: there may be some in it that are nowhere else, so it stays."""

    # The folders it is in now; with ``later`` the one all of it is in once the host has started again.
    folders: tuple[str, ...] = ()
    later: bool = False
    # Where the rest of its directory is, its sign-in files perhaps among it, where not all of that could be removed: it is
    # tried again as the host starts. (With ``later`` nothing of it was removed, and this is not said.)
    undeleted: str = ""


class RuntimeAccounts(Protocol):
    """The accounts the user registered for the runtimes that are given some (``nekopower/acp/account_book.py``).

    What raises, raises ``AccountRefused``. An account is known by its id;
    what else there is of it is for a page (``to_json``).
    """

    def bind(
        self, *, working: Callable[[str, str], Awaitable[list[dict[str, Any]]]],
        let_go: Callable[[str, str], Awaitable[bool]],
    ) -> None: ...
    def to_json(self, account: Any, used_by: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]: ...
    async def accounts(self, runtime: str) -> list[Any]: ...
    async def account(self, runtime: str, account_id: str) -> Any: ...
    async def default(self, runtime: str) -> str: ...
    async def summary(self, runtime: str) -> dict[str, Any] | None: ...
    async def own_sign_in(self, runtime: str) -> dict[str, Any] | None: ...
    async def add_subscription(self, runtime: str, *, name: str = "", understood: bool = False) -> Any: ...
    async def add_key(self, runtime: str, given: Mapping[str, Any], *, name: str = "") -> Any: ...
    async def sign_in(self, runtime: str, account_id: str) -> Any: ...
    async def change_key(self, runtime: str, account_id: str, given: Mapping[str, Any]) -> Any: ...
    async def check(self, runtime: str, account_id: str) -> Any: ...
    def host_way(self, runtime: str) -> Any: ...
    def points_at(self, runtime: str, account_id: str) -> dict[str, str]: ...
    def held(self, runtime: str, account_id: str) -> AbstractAsyncContextManager[None]: ...
    async def rename(self, runtime: str, account_id: str, name: str) -> Any: ...
    async def remove(self, runtime: str, account_id: str) -> Stayed: ...
    async def close(self) -> None: ...


def accounts_of(driver: Any) -> RuntimeAccounts | None:
    """Return where the accounts of a runtime are, or None for one that is given none (it uses the host's models, say)."""
    return getattr(driver, "accounts", None)


class RuntimeDriverSPI(Protocol):
    """Construct one process-local runtime only after it is selected."""

    name: str
    capabilities: RuntimeCapabilities

    def create(self, on_event: EventSink, host: Any) -> Any: ...


class InstalledRuntimeDriver(RuntimeDriverSPI, Protocol):
    """An optional runtime with its own distribution, profile and tool bridge.

    The runtime itself retains the existing AgentRuntime protocol. Installation
    probes may touch disk and are always dispatched to a worker by Runtimes.
    Which runtime new work goes to is the host's to know, not the driver's.
    """

    def installed(self) -> bool: ...
    def unsupported_reason(self, model: Any) -> str | None: ...
    def retry_seconds(self) -> float: ...
    def is_unavailable(self, error: Exception) -> bool: ...
    def approve_plugin(self, command: str, directory: str) -> None: ...
    def supports_device_schemas(self, runtime: Any, model: Any) -> bool: ...
    def opened(self, runtime: Any, session_id: str) -> bool: ...
    def resumed(self, runtime: Any, session_id: str) -> bool: ...
    async def prepare(self, runtime: Any, model: Any) -> None: ...


class StopRuntime(Protocol):
    """The host serializes changes to an installation with live session selection."""

    def __call__(
        self, then: Callable[[], Awaitable[Any]] | None = None, *,
        clear: Callable[[], Awaitable[Any]] | None = None,
    ) -> Awaitable[bool]: ...


class ManagedRuntimeDriver(InstalledRuntimeDriver, Protocol):
    """The additional interface of the runtime console. No runtime is started to inspect it."""

    def forget_session(self, session_dir: Path) -> bool: ...
    async def status(self) -> dict[str, Any]: ...
    async def install(self, stop: StopRuntime, on_progress: Any = None, *, desktop: bool = False) -> None:
        """``desktop``: only what is missing beside the program the desktop app of its maker has, for one that has such."""
        ...

    async def uninstall(self, stop: StopRuntime, *, purge: bool = False) -> None: ...


class PluginRuntimeDriver(ManagedRuntimeDriver, Protocol):
    """A runtime with plugins of its own, which the console adds and removes. Only dsh is one."""

    installation: Any

    def bind_plugin_restart(self, restart: Callable[[bool], Awaitable[bool]]) -> None: ...
    async def plugins(self, runtime: Any) -> dict[str, Any]: ...
    async def restart_for_plugins(
        self, now: bool, stop: StopRuntime, interrupt: Callable[[str, str], Awaitable[Any]],
    ) -> bool: ...
    async def close_plugins(self) -> None: ...


class BuiltinDriver:
    name = RUNTIME_BUILTIN
    capabilities = BUILTIN_CAPABILITIES

    def __init__(self, factory: RuntimeFactory) -> None:
        self._factory = factory

    def create(self, on_event: EventSink, host: Any) -> Any:
        return self._factory(on_event, host)


def _dsh_capabilities() -> RuntimeCapabilities:
    from nekopower.dsh.provider import CAPABILITIES

    return CAPABILITIES


# What the runtimes that are shipped can do, by name, whether they are installed
# or not. Looked up when it is asked for: importing a provider has a cost.
_SHIPPED_CAPABILITIES: dict[str, Callable[[], RuntimeCapabilities]] = {
    RUNTIME_BUILTIN: lambda: BUILTIN_CAPABILITIES,
    RUNTIME_DSH: _dsh_capabilities,
}


def _catalog_capabilities() -> dict[str, Callable[[], RuntimeCapabilities]]:
    """What the kinds of the catalog of agents driven over ACP can do, by name (``nekopower/acp/catalog.py``)."""
    from nekopower.acp.provider import shipped_capabilities

    return shipped_capabilities()


def recorded_capabilities(name: str | None) -> RuntimeCapabilities:
    """Look up what the runtime of a session on record can do, without constructing a host or opening files.

    No name is the built-in runtime's, which has every session that was not
    opened anywhere yet. One nobody knows gets nothing (``UNKNOWN_CAPABILITIES``).
    """
    shipped = _SHIPPED_CAPABILITIES.get(name or RUNTIME_BUILTIN) or _catalog_capabilities().get(name or "")
    return shipped() if shipped is not None else UNKNOWN_CAPABILITIES


@dataclass(frozen=True, slots=True)
class Spending:
    """Who sends the model requests of a session, and with that who pays for them, and what is told of the tokens they use."""

    route: ModelRoute
    usage: UsageReport

    @property
    def counted(self) -> bool:
        """Whether every request is told with what it used: such work is limited by that, and any other by time and messages."""
        return self.usage == "full"


def spending_of(runtime: str | None, account: str | None, capabilities: RuntimeCapabilities | None = None) -> Spending:
    """Return who pays for a session, and what is told of its usage. The one place that decides either.

    By what is on the session's own row, its runtime and its account, and by
    nothing that may be set otherwise since: a session keeps the account it
    was begun with. ``capabilities``: those of a runtime that is registered,
    where whoever asks has them; by default those on record for its name.
    """
    if account == HOST_ACCOUNT:
        return Spending(route="forwarded", usage="full")
    can = capabilities if capabilities is not None else recorded_capabilities(runtime)
    return Spending(route=can.model_route, usage=can.usage)


def legacy_transcript_reason(directory: Path) -> TranscriptReason | None:
    """Read the shipped receipt when a session predates ledger ownership.

    An optional replacement driver must never claim an untagged session.
    This is a blocking disk probe, like RuntimeCapabilities.has_transcript.
    """
    legacy = recorded_capabilities(RUNTIME_DSH)
    if legacy.has_transcript is not None and legacy.has_transcript(directory):
        return legacy.transcript_reason
    return None


def dsh_driver(
    installation: Any = None, factory: InstalledRuntimeFactory | None = None, *, root: Any = None,
) -> PluginRuntimeDriver:
    """Return the driver of dsh, keeping construction injectable for tests."""
    from nekopower.dsh.provider import DshDriver

    return DshDriver(installation, factory, root=root)


def shipped_drivers(
    dsh: Any = None, dsh_factory: InstalledRuntimeFactory | None = None, *, dsh_root: Any = None,
    accounts_root: Any = None, programs_root: Any = None,
) -> tuple[ManagedRuntimeDriver, ...]:
    """Return the optional runtimes this build knows, in the order they are listed; none is started or looked for.

    dsh, then every kind of the catalog of agents driven over ACP
    (``nekopower/acp/catalog.py``), each of which is used where the user installed it.
    ``accounts_root`` is where the accounts registered for those are kept (a
    directory, or what returns it); without it they have the user's own sign-in only.
    ``programs_root`` is where the host installs those it can, as the user asks for one;
    without it, it installs none.
    """
    from nekopower.acp.provider import catalog_drivers

    return (
        dsh_driver(dsh, dsh_factory, root=dsh_root),
        *catalog_drivers(accounts_root=accounts_root, programs_root=programs_root),
    )


def default_dsh_runtime_factory(on_event: EventSink, host: Any, installation: Any) -> Any:
    """Compatibility entry point for callers that supply a standalone installation."""
    return dsh_driver(installation).create(on_event, host)


def plugin_permission_category(command: str) -> str | None:
    """Use the same plugin command parser for required consent and its wording.

    Built-in sessions can also issue these commands. Detection must not depend
    on which runtime owns the session or has already been started.
    """
    from nekopower.dsh.provider import plugin_permission_category as category

    return category(command)


def plugin_command_owner(command: str) -> str | None:
    """A plugin command belongs to its parser's driver, even when issued by builtin."""
    return RUNTIME_DSH if plugin_permission_category(command) is not None else None
