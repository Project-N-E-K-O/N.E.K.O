"""Loop-local bindings for services that the merged launcher actually owns.

An environment flag, imported ASGI module or a loopback address cannot prove
co-residency. Only the launcher installs a binding, before starting lifespan,
and only a successful signed readiness check opens direct ASGI requests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
import os


class MergedRuntime:
    """Identity of one launcher run. Bridges can pair during service startup."""

    def __init__(
        self,
        apps: Sequence[tuple[object, int, str]],
        servers: Mapping[str, object],
        stopping: Callable[[], bool],
    ) -> None:
        self.pid = os.getpid()
        self.stopping = stopping
        self.services = {
            name.lower(): (app, port, servers[name]) for app, port, name in apps
        }
        self.tasks: tuple[asyncio.Task, ...] = ()

    def mark_ready(self, tasks: Mapping[str, asyncio.Task]) -> None:
        if {name.lower() for name in tasks} != self.services.keys():
            raise ValueError("Merged service task set does not match launcher applications")
        self.tasks = tuple(tasks.values())


# ContextVars would be lost on callbacks submitted by a worker thread. The
# owner loop is also the only thread allowed to mutate its server task sets.
_bindings: dict[asyncio.AbstractEventLoop, MergedRuntime] = {}


@contextmanager
def bind_merged_runtime(
    apps: Sequence[tuple[object, int, str]],
    servers: Mapping[str, object],
    *,
    stopping: Callable[[], bool],
) -> Iterator[MergedRuntime]:
    loop = asyncio.get_running_loop()
    if loop in _bindings:
        raise RuntimeError("A merged runtime already owns this event loop")
    runtime = MergedRuntime(apps, servers, stopping)
    _bindings[loop] = runtime
    try:
        yield runtime
    finally:
        del _bindings[loop]


def current_merged_runtime() -> MergedRuntime | None:
    """Return this loop's binding during startup and normal service only."""
    try:
        runtime = _bindings.get(asyncio.get_running_loop())
    except RuntimeError:
        return None
    if runtime is None or runtime.pid != os.getpid() or runtime.stopping():
        return None
    if any(task.done() or task.cancelling() for task in runtime.tasks):
        return None
    return runtime


def _ready_service(service: str, port: int | None) -> tuple[object, object] | None:
    runtime = current_merged_runtime()
    if runtime is None or not runtime.tasks:
        return None
    entry = runtime.services.get(service)
    if entry is None:
        return None
    app, bound_port, server = entry
    if port is not None and port != bound_port:
        return None
    if not getattr(server, "started", False) or getattr(server, "should_exit", False):
        return None
    return app, server


def get_merged_app(service: str, *, port: int | None = None) -> object | None:
    """Resolve a ready ASGI application on the owning event loop."""
    entry = _ready_service(service, port)
    return entry[0] if entry is not None else None


def register_merged_request(
    service: str,
    *,
    app: object,
    task: asyncio.Task,
    port: int,
) -> bool:
    """Include a dedicated direct request in Uvicorn's normal shutdown drain.

    Check again at admission, before starting any ASGI work. A caller that
    cannot join this server's drain must use the normal HTTP transport.
    """
    entry = _ready_service(service, port)
    if entry is None or entry[0] is not app:
        return False
    if task.get_loop() is not asyncio.get_running_loop() or task.done() or task.cancelling():
        return False
    tasks = getattr(getattr(entry[1], "server_state", None), "tasks", None)
    if not isinstance(tasks, set):
        return False
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return True
