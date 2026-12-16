"""Short-lived work for an existing role. All lifecycle state lives in SessionKernel."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from collections.abc import Iterator
from typing import Protocol

from .sessions import SessionError, SessionHandle, SessionKernel


class _PartitionHost(Protocol):
    """The session state a partition needs from its owner."""

    @property
    def kernel(self) -> SessionKernel: ...

    @property
    def root(self) -> SessionHandle: ...

    def current(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Partition:
    """Trusted host policy. Executors cannot grant themselves tools or speech."""

    kind: str
    priority: int
    ttl: float
    max_bytes: int
    concurrency: int = 1

    def __post_init__(self):
        if (
            type(self.kind) is not str
            or not self.kind.isidentifier()
            or len(self.kind) > 64
            or type(self.priority) is not int
            or not 0 <= self.priority < 100
            or type(self.ttl) not in (float, int)
            or not 0 < self.ttl <= 3600
            or type(self.max_bytes) is not int
            or not 2 <= self.max_bytes <= 65536
            or type(self.concurrency) is not int
            or not 1 <= self.concurrency <= 4096
        ):
            raise SessionError("invalid partition policy")

    @contextmanager
    def work(
        self, host: _PartitionHost, *, preemptible: bool = False
    ) -> Iterator[SessionHandle]:
        """The host owns the handle. Its executor receives only allowed inputs."""
        kernel = host.kernel
        # A revoked executor may still be draining its transport. Its context
        # removes the registration on actual exit, freeing this partition.
        if (
            not host.current()
            # These short-lived partitions all return a result to the role.
            # Ordinary worker forks do not require their parent to read.
            or not kernel.may_read(host.root)
            or sum(
                row.kind == self.kind and row.parent_id == host.root.session_id
                for row in kernel.list_sessions()
            )
            >= self.concurrency
        ):
            raise SessionError("partition unavailable")
        branch = kernel.fork(
            host.root,
            self.kind,
            permissions={"publish", "share"},
            priority=self.priority,
            ttl=self.ttl,
            max_bytes=self.max_bytes,
            preemptible=preemptible,
        )
        try:
            yield branch
        finally:
            with suppress(SessionError):
                kernel.destroy(branch)

    async def wait_read(
        self, host: _PartitionHost | None, branch: SessionHandle | None, request, *,
        current, revision: int = 0, disconnected=None, poll: float = 0.1, name=None,
    ):
        """Keep an outstanding read inside work(), including transport drain.

        Callers supply a cold factory and their own authority checks. A legacy
        read without a kernel still observes its original local deadline.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.ttl
        changed = None
        if host is not None:
            reader = host.root
            info = host.kernel.query(branch)
            if (
                not info or info.parent_id != reader.session_id or info.kind != self.kind
                or info.status != "active" or info.revision != revision
            ):
                return None
            if revision and not host.kernel.can_read(reader, branch, revision=revision):
                return None
            try:
                if revision:
                    changed, remaining = host.kernel.watch_projection(branch, revision)
                    deadline = min(deadline, loop.time() + remaining)
                else:
                    changed = host.kernel.watch_revision(branch, 0)
            except SessionError:
                # Subscribing advances the kernel clock and can cross the deadline.
                return None

        def live():
            # Kernel expiry is lazy and its clock may advance independently.
            if host is not None:
                if host.root is not reader or not host.current():
                    return False
                if revision:
                    if not host.kernel.can_read(reader, branch, revision=revision):
                        return False
                elif host.kernel.query(branch) is None:
                    return False
            return (changed is None or not changed.done()) and loop.time() < deadline and current()

        async def start():
            return await request(live) if live() else None

        if not live() or (disconnected is not None and await disconnected()):
            return None
        task = asyncio.create_task(start(), name=name)
        pending = {task, changed} if changed is not None else {task}
        try:
            # Revision loss wakes immediately. Other inputs have no common signal.
            while not task.done():
                if not live() or (disconnected is not None and await disconnected()):
                    return None
                await asyncio.wait(pending, timeout=min(poll, deadline - loop.time()),
                                   return_when=asyncio.FIRST_COMPLETED)
            return task.result() if live() else None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            elif not task.cancelled():
                # A transport error and revocation can complete together.
                task.exception()
