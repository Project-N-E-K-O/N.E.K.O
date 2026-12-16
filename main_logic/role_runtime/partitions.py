"""Short-lived work for an existing role. All lifecycle state lives in SessionKernel."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Iterator
from typing import Protocol

from .sessions import SessionError, SessionHandle, SessionKernel, _settle


class _PartitionHost(Protocol):
    """The session state a partition needs from its owner."""

    @property
    def kernel(self) -> SessionKernel:
        raise NotImplementedError

    @property
    def root(self) -> SessionHandle:
        raise NotImplementedError

    def current(self) -> bool:
        raise NotImplementedError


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
        with kernel.scoped_fork(
            host.root,
            self.kind,
            permissions={"publish", "share"},
            priority=self.priority,
            ttl=self.ttl,
            max_bytes=self.max_bytes,
            preemptible=preemptible,
        ) as branch:
            yield branch

    async def wait_read(
        self, host: _PartitionHost | None, branch: SessionHandle | None, request, *,
        current, revision: int = 0, disconnected=None, poll: float = 0.1, name=None,
    ):
        """Keep an outstanding read inside work(), including transport drain.

        Revision zero watches the unpublished state. The first publication
        invalidates that read, including a request completing in the same turn.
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
                else:
                    changed, remaining = host.kernel.watch_revision_lifetime(branch, 0)
                if remaining is not None:
                    deadline = min(deadline, loop.time() + remaining)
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

        ready = asyncio.Event() if disconnected is not None else None

        async def observe():
            # Only the first successful check admits the read. Later checks
            # must not block the deadline, task completion or revision changes.
            while live():
                if await disconnected():
                    return
                ready.set()
                await asyncio.sleep(poll)

        async def start():
            if ready is not None:
                await ready.wait()
            return await request(live) if live() else None

        workers = []
        try:
            if not live():
                return None
            task = asyncio.create_task(start(), name=name)
            workers.append(task)
            observer = None
            if ready is not None:
                observer = asyncio.create_task(observe())
                workers.append(observer)
            pending = set(workers)
            if changed is not None:
                pending.add(changed)
            try:
                while live():
                    if observer is not None and observer.done():
                        observer.result()
                        return None
                    if task.done():
                        break
                    await asyncio.wait(
                        pending, timeout=min(poll, deadline - loop.time()),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                else:
                    return None
            finally:
                for worker in workers:
                    if not worker.done():
                        worker.cancel()
                cancelled = await _settle(asyncio.gather(*workers, return_exceptions=True))
                if cancelled is not None:
                    raise cancelled
            return task.result() if live() else None
        finally:
            if changed is not None:
                changed.cancel()
