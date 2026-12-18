"""Host/runtime contracts and the two shipped runtime registrations.

Only this composition boundary resolves the optional provider. A profile is
also available for an older ledger entry when no driver is installed.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from nekopower.dsh.provider import DshDriver

RUNTIME_BUILTIN = "builtin"
RUNTIME_DSH = "dsh"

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


def installation_driver(
    installation: Any = None, factory: InstalledRuntimeFactory | None = None, *, root: Any = None,
) -> DshDriver:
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
