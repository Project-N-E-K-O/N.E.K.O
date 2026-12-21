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

"""Host/runtime contracts and the two shipped runtime registrations.

Only this composition boundary resolves the optional provider. A profile is
also available for an older ledger entry when no driver is installed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

RUNTIME_BUILTIN = "builtin"
RUNTIME_DSH = "dsh"
LEGACY_SESSION_RUNTIMES = frozenset((RUNTIME_BUILTIN, RUNTIME_DSH))

# Public console and model feedback codes, independent of the runtime name.
TranscriptReason = Literal["other_runtime", "dsh"]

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
    """Features used by the host to schedule, resume and authorize one session."""

    owns_transcript: bool = False
    counts_requests: bool = True
    per_session_model: bool = True
    compaction_is_activity: bool = False
    native_actions: NativeActions | None = None
    # A replacement provider may keep its session receipt outside the two
    # shipped transcript formats. The host invokes this only on a worker.
    has_transcript: Callable[[Path], bool] | None = None
    # Only a driver that owns transcripts uses this code. Keep the shipped
    # console's legacy reason without naming future providers in UI strings.
    transcript_reason: TranscriptReason = "other_runtime"
    # A process-wide system prompt needs explicit role and retained-tool
    # reminders on the first message, independently of native action auditing.
    preset_in_message: bool = False


BUILTIN_CAPABILITIES = RuntimeCapabilities()


class RuntimeDriverSPI(Protocol):
    """Construct one process-local runtime only after it is selected."""

    name: str
    capabilities: RuntimeCapabilities

    def create(self, on_event: EventSink, host: Any) -> Any: ...


class InstalledRuntimeDriver(RuntimeDriverSPI, Protocol):
    """An optional runtime with its own distribution, profile and tool bridge.

    The runtime itself retains the existing AgentRuntime protocol. Installation
    probes may touch disk and are always dispatched to a worker by Runtimes.
    """

    def installed(self) -> bool: ...
    def wanted(self) -> bool: ...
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

    installation: Any

    def bind_plugin_restart(self, restart: Callable[[bool], Awaitable[bool]]) -> None: ...
    def forget_session(self, session_dir: Path) -> bool: ...
    async def status(self) -> dict[str, Any]: ...
    async def install(self, stop: StopRuntime, on_progress: Any = None) -> None: ...
    async def uninstall(self, stop: StopRuntime, *, purge: bool = False) -> None: ...
    async def set_preference(self, preference: str) -> None: ...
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


def recorded_capabilities(name: str | None) -> RuntimeCapabilities:
    """Look up a persisted session without constructing a host or opening files.

    A legacy or unknown runtime gets no native permission namespace.
    """
    if name == RUNTIME_DSH:
        from nekopower.dsh.provider import CAPABILITIES

        return CAPABILITIES
    return BUILTIN_CAPABILITIES


def legacy_transcript_reason(directory: Path) -> TranscriptReason | None:
    """Read the shipped receipt when a session predates ledger ownership.

    An optional replacement driver must never claim an untagged session.
    This is a blocking disk probe, like RuntimeCapabilities.has_transcript.
    """
    legacy = recorded_capabilities(RUNTIME_DSH)
    if legacy.has_transcript is not None and legacy.has_transcript(directory):
        return legacy.transcript_reason
    return None


def installation_driver(
    installation: Any = None, factory: InstalledRuntimeFactory | None = None, *, root: Any = None,
) -> ManagedRuntimeDriver:
    """Register the shipped provider, keeping construction injectable for tests."""
    from nekopower.dsh.provider import DshDriver

    return DshDriver(installation, factory, root=root)


def default_dsh_runtime_factory(on_event: EventSink, host: Any, installation: Any) -> Any:
    """Compatibility entry point for callers that supply a standalone installation."""
    return installation_driver(installation).create(on_event, host)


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
