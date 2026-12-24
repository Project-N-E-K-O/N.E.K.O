"""Role-owned session registry. Synchronous transitions run on one event loop.

Only trusted host adapters hold the kernel. Branches get a revocable binding,
never authority to register themselves or choose their own visibility.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from . import session_store


class SessionError(ValueError):
    """The host must refresh ownership, inputs or resources before retrying."""


class SessionBusy(SessionError):
    """Transient capacity refusal. No registration or revocation took place."""


@dataclass(frozen=True, slots=True, repr=False)
class Leaf:
    kind: str
    priority: int
    max_bytes: int
    projection: dict | None = None


async def _settle(future: asyncio.Future) -> asyncio.CancelledError | None:
    """Wait through caller cancellation without passing it to owned work.

    The owner must inspect the outcome and then re-raise the cancellation.
    """
    cancelled = None
    while not future.done():
        try:
            await asyncio.wait({future})
        except asyncio.CancelledError as exc:
            cancelled = exc
    return cancelled


@contextmanager
def cancel_on_change(
    changed: asyncio.Future[None], *, interruptible: Callable[[], bool] | None = None,
) -> Iterator[None]:
    """Bind a disposable in-task read to its kernel revision subscription.

    The caller owns its deadline and checks domain authority. A veto lets
    transport cleanup finish, but never admits a result after revocation.
    """
    reader = asyncio.current_task()
    if reader is None or changed.done():
        raise asyncio.CancelledError
    armed = True

    def revoke(_):
        # remove_done_callback cannot recall an already queued callback.
        if (armed and not reader.done() and not reader.cancelling()
                and (interruptible is None or interruptible())):
            reader.cancel()

    changed.add_done_callback(revoke)
    try:
        yield
        if changed.done():  # Revoked before callback delivery or cancellation swallowed.
            raise asyncio.CancelledError
    finally:
        armed = False
        changed.remove_done_callback(revoke)


def _identifier(value: str) -> str:
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > 256
        or not value.isprintable()
        or len(value.encode()) > 512
    ):
        raise SessionError("invalid identifier")
    return value


def _number(value: float) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1e15:
        raise SessionError("invalid time")
    return value


def _integer(value: int, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise SessionError("invalid session limit")
    return value


# Reserve both a projection and a progress value per session. Bound even
# hosts opting into thousands of entries and the largest per-entry limit.
_MAX_ALLOCATED = 4 * 1024 * 1024
_PERMISSIONS = frozenset({"fork", "read", "publish", "share", "progress"})
_TERMINAL = {"cancelled", "finished", "expired"}


def _grants(value: frozenset[str]) -> frozenset[str]:
    if type(value) not in (set, frozenset) or not value <= _PERMISSIONS:
        raise SessionError("unknown permissions")
    return frozenset(value)


def _encode(payload: dict, limit: int) -> bytes:
    # No implicit tuple conversion, integer keys, NaN, or unbounded nested trees.
    remaining = limit

    def visit(value, depth):
        nonlocal remaining
        remaining -= 1
        if depth > 8 or remaining < 0:
            raise SessionError("projection too complex")
        if type(value) is dict:
            for key, item in value.items():
                if type(key) is not str:
                    raise SessionError("non-string key")
                visit(key, depth + 1)
                visit(item, depth + 1)
        elif type(value) is list:
            for item in value:
                visit(item, depth + 1)
        elif type(value) is str:
            remaining -= len(value)
            if remaining < 0:
                raise SessionError("projection too long")
        elif value is None or type(value) is bool:
            return
        elif type(value) is int and abs(value) <= 2**53 - 1:
            return
        elif type(value) is float and math.isfinite(value):
            return
        else:
            raise SessionError("unsupported projection value")

    if type(payload) is not dict:
        raise SessionError("expected dictionary")
    visit(payload, 0)
    try:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeError:
        raise SessionError("invalid unicode") from None
    if len(data) > limit:
        raise SessionError("projection exceeds budget")
    return data


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class SessionHandle:
    session_id: str


@dataclass(frozen=True, slots=True, repr=False)
class SessionInfo:
    session_id: str
    kind: str
    parent_id: str | None
    revision: int
    status: str
    priority: int
    deadline: float | None
    max_bytes: int


@dataclass(slots=True, repr=False)
class _Session:
    info: SessionInfo
    handle: SessionHandle
    permissions: frozenset[str]
    projection: bytes | None = None
    expires: float | None = None
    progress: bytes | None = None
    preemptible: bool = False
    projection_changed: set[asyncio.Future[None]] | None = None

    def signal(self) -> asyncio.Future[None]:
        """Each reader owns its wait and can cancel it without waking peers."""
        signal = asyncio.get_running_loop().create_future()
        if self.projection_changed is None:
            self.projection_changed = set()
        self.projection_changed.add(signal)
        signal.add_done_callback(self.projection_changed.discard)
        return signal

    def notify_change(self) -> None:
        signals, self.projection_changed = self.projection_changed, None
        if signals is not None:
            # done() must be visible immediately, before callbacks run.
            for signal in signals:
                if not signal.done():
                    signal.set_result(None)

    def current(self, expected: int | None) -> bool:
        return expected is None or (
            type(expected) is int and expected == self.info.revision
        )

    def clear(self, status: str) -> None:
        self.notify_change()
        self.permissions = frozenset()
        self.projection = self.expires = None
        self.info = replace(self.info, status=status, revision=self.info.revision + 1)


@dataclass(slots=True, eq=False, repr=False)
class PreparedGroup:
    """Validated, unpublished projections. No handle or seat in the registry."""

    parent: SessionHandle
    revision: int
    _rows: tuple[_Session, ...]
    _consumed: bool = False

    def discard(self) -> None:
        if self._consumed:
            return
        self._consumed = True
        for row in self._rows:
            row.notify_change()

    def watch(self, index: int) -> asyncio.Future[None]:
        """Attach before commitment. Does not grant a readable branch."""
        if self._consumed:
            raise SessionError("preparation already consumed")
        return self._rows[index].signal()


class SessionKernel:
    """Single-owner event loop. No implicit model calls, callbacks or storage."""

    def __init__(
        self,
        role_id: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_active: int = 16,
        max_sessions: int = 128,
        reserved: int = 1,
    ):
        self._role_id = _identifier(role_id)
        self._clock = clock
        self._limit = _integer(max_sessions, 1, 4096)
        self._active_limit = _integer(max_active, 1, 4096)
        self._reserved = _integer(reserved, 0, max_active)
        self._sessions: dict[str, _Session] = {}
        self._generation = 0
        self._on_change: Callable[[], None] | None = None
        self._allocated = 0
        self._next_expiry = math.inf
        self._save_lock = asyncio.Lock()
        self._path: Path | None = None

    @property
    def role_id(self) -> str:
        return self._role_id

    def _find(self, handle: SessionHandle) -> _Session | None:
        if type(handle) is not SessionHandle or type(handle.session_id) is not str:
            return None
        row = self._sessions.get(handle.session_id)
        return row if row and row.handle is handle else None

    def _require(self, handle: SessionHandle, *states: str) -> _Session:
        row = self._find(handle)
        if row is None or (states and row.info.status not in states):
            raise SessionError("stale or inactive handle")
        return row

    def _admit(self, *priorities: int, may_preempt: bool, check_only: bool = False) -> None:
        active = [row for row in self._sessions.values() if row.info.status == "active"]
        need = max(
            len(active) + len(priorities) - self._active_limit,
            sum(row.info.priority < 100 for row in active) + sum(p < 100 for p in priorities)
            - (self._active_limit - self._reserved),
        )
        if need <= 0:
            return
        if not may_preempt:
            raise SessionBusy("no active slot")
        # Match the strongest incoming requests to the cheapest disposable
        # leaves, weakest first. Ties among victims retain insertion order.
        victims = sorted((row for row in active if row.preemptible),
                         key=lambda row: row.info.priority)[:need]
        if len(victims) != need or any(
            row.info.priority >= priority
            for row, priority in zip(victims, sorted(priorities)[-need:], strict=True)
        ):
            raise SessionBusy("no active slot")
        if check_only:
            return
        for victim in victims:
            victim.clear("cancelled")  # Registered until its executor drains.

    def _prepare(
        self,
        parent: _Session | None,
        kind: str,
        permissions: frozenset[str],
        priority: int,
        ttl: float | None,
        max_bytes: int,
        now: float,
        *,
        preemptible: bool = False,
    ) -> _Session:
        _integer(priority, 0, 100)
        _integer(max_bytes, 2, 65536)
        grants = _grants(permissions)
        if parent and (
            "fork" not in parent.permissions
            or not grants <= parent.permissions
            or priority == 100
            or priority > parent.info.priority
            or max_bytes > parent.info.max_bytes
        ):
            raise SessionError("branch exceeds parent authority")
        deadline = None
        if ttl is not None:
            deadline = now + _number(ttl)
            if deadline <= now:
                raise SessionError("deadline elapsed")
        if parent and parent.info.deadline is not None:
            deadline = (
                min(deadline, parent.info.deadline)
                if deadline is not None
                else parent.info.deadline
            )
        if type(preemptible) is not bool or (
            preemptible and (parent is None or "fork" in grants or "progress" in grants)
        ):
            raise SessionError("only non-durable leaf work may yield a slot")
        handle = SessionHandle(uuid4().hex)
        info = SessionInfo(
            handle.session_id,
            _identifier(kind),
            parent.info.session_id if parent else None,
            0,
            "active",
            priority,
            deadline,
            max_bytes,
        )
        return _Session(info, handle, grants, preemptible=preemptible)

    def _register(self, rows: tuple[_Session, ...], *, check_only: bool = False) -> None:
        # A cancelled leaf still occupies its registration and byte allowance.
        if len(self._sessions) + len(rows) > self._limit:
            raise SessionBusy("session registry full")
        cost = sum(row.info.max_bytes for row in rows)
        if self._allocated + cost > _MAX_ALLOCATED:
            raise SessionBusy("role byte budget exhausted")
        self._admit(*(row.info.priority for row in rows), may_preempt=not rows[0].preemptible,
                    check_only=check_only)
        if check_only:
            return
        self._allocated += cost
        for row in rows:
            self._sessions[row.info.session_id] = row
            if row.info.deadline is not None:
                self._next_expiry = min(self._next_expiry, row.info.deadline)

    def _register_one(self, row: _Session) -> SessionHandle:
        self._register((row,))
        return row.handle

    def supports_children(self, count: int) -> bool:
        """Configured ceiling below a priority-100 root, ignoring transient occupancy."""
        return count <= min(self._limit - 1, self._active_limit - max(1, self._reserved))

    def fork_group(
        self, parent: SessionHandle, leaves: tuple[Leaf, ...], *,
        permissions: frozenset[str], ttl: float, preemptible: bool = False,
        private_parent: str | None = None, prepare_only: bool = False,
    ) -> tuple[SessionHandle, ...] | PreparedGroup:
        """Validate the complete grant and projections before taking any seat.

        An optional private reader precedes its one leaf in the result. Only
        that reader can see the projection. It survives leaf replacement,
        with no deadline beyond its own ancestor's and no progress grant.
        """
        now = self._tick()
        owner = self._require(parent, "active")
        if type(prepare_only) is not bool or (prepare_only and private_parent is not None):
            raise SessionError("only direct leaves can be prepared")
        if type(leaves) is not tuple or not 1 <= len(leaves) <= self._limit:
            raise SessionError("invalid group size")
        grants = _grants(permissions)
        if "fork" in grants or "progress" in grants:
            raise SessionError("group members must be temporary leaves")
        ttl = _number(ttl)
        rows = []
        size = 0
        for leaf in leaves:
            if type(leaf) is not Leaf:
                raise SessionError("invalid leaf")
            if private_parent is not None:
                if len(leaves) != 1 or preemptible or grants != {"publish", "share"}:
                    raise SessionError("invalid private reader group")
                owner = self._prepare(owner, private_parent, grants | {"read", "fork"},
                                      leaf.priority, None, leaf.max_bytes, now)
                rows.append(owner)
                size += owner.info.max_bytes
            row = self._prepare(owner, leaf.kind, grants, leaf.priority, ttl, leaf.max_bytes, now,
                                preemptible=preemptible)
            size += row.info.max_bytes
            if size > _MAX_ALLOCATED:
                raise SessionError('group exceeds role budget')
            if leaf.projection is not None:
                if "publish" not in grants:
                    raise SessionError("publish not authorised")
                row.projection = _encode(leaf.projection, leaf.max_bytes)
                row.expires = row.info.deadline
                row.info = replace(row.info, revision=1)
            rows.append(row)
        if prepare_only and (grants != {"publish", "share"} or rows[0].projection is None
                             or "read" not in owner.permissions):
            raise SessionError("missing private evidence or reader")
        self._register(tuple(rows), check_only=prepare_only)
        if prepare_only:
            return PreparedGroup(parent, owner.info.revision, tuple(rows))
        return tuple(row.handle for row in rows)

    def can_read_prepared(self, parent: SessionHandle, group: PreparedGroup) -> bool:
        now = self._tick()
        owner = self._reader(parent)
        return (not group._consumed and owner is not None and group.parent is parent
                and owner.info.revision == group.revision and group._rows[0].info.deadline > now)

    def prepared_evidence(self, parent: SessionHandle, group: PreparedGroup) -> dict:
        """Only the original reader can build the private model request."""
        if not self.can_read_prepared(parent, group):
            raise SessionError("preparation expired")
        return json.loads(group._rows[0].projection)

    def commit_group(self, group: PreparedGroup) -> tuple[SessionHandle, ...]:
        """Recompute the exact victims now. No scheduling, I/O or policy callback."""
        try:
            if not self.can_read_prepared(group.parent, group):
                raise SessionError("preparation expired or used")
            self._register(group._rows)
        except SessionError:
            group.discard()
            raise
        # The registered rows now own the existing signals until their next change.
        group._consumed = True
        return tuple(row.handle for row in group._rows)

    def create(
        self,
        kind: str,
        *,
        permissions: frozenset[str] = frozenset(),
        priority: int = 50,
        ttl: float | None = None,
        max_bytes: int = 2048,
    ) -> SessionHandle:
        now = self._tick()
        return self._register_one(self._prepare(None, kind, permissions, priority, ttl, max_bytes, now))

    def fork(
        self,
        parent: SessionHandle,
        kind: str,
        *,
        permissions: frozenset[str] = frozenset(),
        priority: int | None = None,
        ttl: float | None = None,
        max_bytes: int | None = None,
        preemptible: bool = False,
    ) -> SessionHandle:
        now = self._tick()
        owner = self._require(parent, "active")
        row = self._prepare(
            owner,
            kind,
            permissions,
            min(owner.info.priority, 50) if priority is None else priority,
            ttl,
            owner.info.max_bytes if max_bytes is None else max_bytes,
            now,
            preemptible=preemptible,
        )
        return self._register_one(row)

    @contextmanager
    def scoped_fork(self, parent: SessionHandle, kind: str, **options) -> Iterator[SessionHandle]:
        """Release this registration even if a resume rotates its execution handle."""
        branch = self.fork(parent, kind, **options)
        row = self._require(branch)
        try:
            yield branch
        finally:
            if self._sessions.get(branch.session_id) is row:
                self.destroy(row.handle)

    def query(self, handle: SessionHandle) -> SessionInfo | None:
        self._tick()
        row = self._find(handle)
        return row.info if row else None

    def list_sessions(self) -> tuple[SessionInfo, ...]:
        self._tick()
        return tuple(row.info for row in self._sessions.values())

    def publish(
        self,
        handle: SessionHandle,
        payload: dict,
        *,
        ttl: float = 15,
        expected_revision: int | None = None,
    ) -> int:
        now = self._tick()
        row = self._require(handle, "active")
        if "publish" not in row.permissions or not row.current(expected_revision):
            raise SessionError("publish not authorised or stale")
        expires = now + _number(ttl)
        if expires <= now:
            raise SessionError("projection already expired")
        row.projection = _encode(payload, row.info.max_bytes)
        row.notify_change()
        row.expires = expires
        self._next_expiry = min(self._next_expiry, expires)
        row.info = replace(row.info, revision=row.info.revision + 1)
        return row.info.revision

    def watch_revision(self, source: SessionHandle, revision: int) -> asyncio.Future[None]:
        """Host signal for invalidation, including before the first publication.

        The caller owns this subscription and should cancel it when finished.
        The owner keeps its original deadline. Callbacks run off the mutation stack.
        """
        return self.watch_revision_lifetime(source, revision)[0]

    def watch_revision_lifetime(
        self, source: SessionHandle, revision: int,
    ) -> tuple[asyncio.Future[None], float | None]:
        """Subscribe and report the remaining session lifetime at the same clock tick."""
        now = self._tick()
        row = self._require(source, "active")
        if type(revision) is not int or not row.current(revision):
            raise SessionError("stale revision")
        deadline = row.info.deadline
        return row.signal(), None if deadline is None else deadline - now

    def watch_projection(self, source: SessionHandle, revision: int) -> tuple[asyncio.Future[None], float]:
        """An independent subscription to changes of one published projection.

        No callbacks run on the transition stack. The caller must also honor
        the remaining lifetime because kernel expiry is lazy.
        """
        now = self._tick()
        row = self._require(source, "active")
        if type(revision) is not int or not row.current(revision) or row.expires is None:
            raise SessionError("stale projection")
        expires = row.expires
        if row.info.deadline is not None:
            expires = min(expires, row.info.deadline)
        return row.signal(), expires - now

    def read(
        self,
        reader: SessionHandle,
        source: SessionHandle,
        *,
        revision: int | None = None,
        max_bytes: int | None = None,
    ) -> dict | None:
        data = self._readable(reader, source, revision, max_bytes)
        return json.loads(data) if data is not None else None

    def reader_info(self, reader: SessionHandle) -> SessionInfo | None:
        """Snapshot the active read grant and its revision in one clock sample."""
        self._tick()
        row = self._reader(reader)
        return row.info if row else None

    def may_read(self, reader: SessionHandle) -> bool:
        """Preflight a result recipient. Only read/can_read verify a specific result."""
        return self.reader_info(reader) is not None

    def _reader(self, handle: SessionHandle) -> _Session | None:
        row = self._find(handle)
        return row if row and row.info.status == "active" and "read" in row.permissions else None

    def can_read(
        self,
        reader: SessionHandle,
        source: SessionHandle,
        *,
        revision: int | None = None,
        max_bytes: int | None = None,
    ) -> bool:
        """Check the current grant without decoding. A subsequent read checks again."""
        return self._readable(reader, source, revision, max_bytes) is not None

    def _readable(
        self, reader: SessionHandle, source: SessionHandle, revision: int | None, max_bytes: int | None,
    ) -> bytes | None:
        # Only publish installs a projection, as validated immutable JSON.
        # Restoring progress never restores a readable projection.
        self._tick()
        target, row = self._reader(reader), self._find(source)
        if not target or not row or row.projection is None:
            return None
        if target is not row and (
            row.info.parent_id != target.info.session_id
            or "share" not in row.permissions
        ):
            return None
        if revision is not None and (
            type(revision) is not int or revision != row.info.revision
        ):
            return None
        if max_bytes is not None and (
            type(max_bytes) is not int or len(row.projection) > max_bytes
        ):
            return None
        return row.projection

    def _cascade(self, root: _Session, status: str) -> None:
        # Insertion order is topological, including after restoration.
        changed = False
        affected = {root.info.session_id}
        for row in self._sessions.values():
            if row is not root and row.info.parent_id not in affected:
                continue
            affected.add(row.info.session_id)
            # A terminal child still makes its ancestors durable.
            changed |= row.progress is not None
            if row.info.status not in _TERMINAL:
                row.clear(
                    status if row is root or status != "finished" else "cancelled"
                )

        if changed and self._on_change:
            self._on_change()

    def _tick(self) -> float:
        now = _number(self._clock())
        # Renewals may leave an early bound. Rebuild lazily at that time.
        if now < self._next_expiry:
            return now
        self._next_expiry = math.inf
        expired = set()
        for row in self._sessions.values():
            info = row.info
            if info.status in _TERMINAL:
                continue
            if info.parent_id in expired or (
                info.deadline is not None and now >= info.deadline
            ):
                expired.add(info.session_id)
                row.clear("expired")
                continue
            if info.deadline is not None:
                self._next_expiry = min(self._next_expiry, info.deadline)
            if row.expires is not None:
                if now >= row.expires:
                    row.notify_change()
                    row.projection = row.expires = None
                    row.info = replace(info, revision=info.revision + 1)
                else:
                    self._next_expiry = min(self._next_expiry, row.expires)
        return now

    def expire(self) -> int:
        """Count newly expired sessions. Expiring a projection alone is silent."""
        prior = sum(row.info.status == "expired" for row in self._sessions.values())
        self._tick()
        return (
            sum(row.info.status == "expired" for row in self._sessions.values()) - prior
        )

    def pause(self, handle: SessionHandle) -> None:
        self._tick()
        self._cascade(self._require(handle, "active"), "paused")

    def resume(
        self, handle: SessionHandle, *, permissions: frozenset[str]
    ) -> SessionHandle:
        self._tick()
        row = self._require(handle, "paused")
        grants = _grants(permissions)
        if row.preemptible and ("fork" in grants or "progress" in grants):
            raise SessionError("preemptible work must stay a leaf")
        if row.info.parent_id:
            parent = self._sessions[row.info.parent_id]
            if "fork" not in parent.permissions or not grants <= parent.permissions:
                raise SessionError("parent has not reauthorised branch")
        self._admit(row.info.priority, may_preempt=not row.preemptible)
        row.clear("active")
        row.permissions = grants
        row.handle = SessionHandle(row.info.session_id)
        if self._on_change and row.progress is not None:
            self._on_change()
        return row.handle

    def cancel(self, handle: SessionHandle) -> None:
        self._tick()
        self._cascade(self._require(handle, "active", "paused"), "cancelled")

    def finish(self, handle: SessionHandle) -> None:
        self._tick()
        self._cascade(self._require(handle, "active"), "finished")

    def destroy(self, handle: SessionHandle) -> None:
        """Explicitly forget the whole branch, including terminal records."""
        self._tick()
        row = self._require(handle)
        removed = {row.info.session_id}
        for other in self._sessions.values():
            if other.info.parent_id in removed:
                removed.add(other.info.session_id)
        changed = False
        for key in removed:
            deleted = self._sessions.pop(key)
            deleted.notify_change()
            self._allocated -= deleted.info.max_bytes
            changed |= deleted.progress is not None
        if changed and self._on_change:
            self._on_change()

    def record_progress(
        self,
        handle: SessionHandle,
        progress: dict,
        *,
        expected_revision: int | None = None,
    ) -> int:
        """Host-approved durable progress only. Never put grants or actions here."""
        self._tick()
        row = self._require(handle, "active")
        if row.info.deadline is not None:
            raise SessionError("temporary sessions cannot retain progress")
        if "progress" not in row.permissions or not row.current(expected_revision):
            raise SessionError("progress not authorised")
        data = _encode(progress, row.info.max_bytes)
        changed = data != row.progress
        row.progress = data
        row.notify_change()
        row.projection = row.expires = None
        row.info = replace(row.info, revision=row.info.revision + 1)
        if changed and self._on_change:
            self._on_change()
        return row.info.revision

    def progress(self, handle: SessionHandle) -> dict | None:
        self._tick()
        row = self._find(handle)
        if row and "progress" in row.permissions and row.progress is not None:
            return json.loads(row.progress)
        return None

    def recovery_handle(self, session_id: str) -> SessionHandle:
        """Host-only lookup. Does not activate or grant access to stored progress."""
        self._tick()
        row = self._sessions.get(_identifier(session_id))
        if row is None or row.info.status == "active":
            raise SessionError("not a dormant session")
        return row.handle

    async def _attach(self, path: Path, notify: Callable[[], None]) -> None:
        """Merge dormant roots in one loop turn, leaving live handles untouched."""
        path = Path(path).absolute()
        async with self._save_lock:
            if self._path is not None:
                raise SessionError("checkpoint already bound")
            loaded = SessionKernel(self.role_id, max_sessions=self._limit)
            await asyncio.to_thread(loaded._load_checkpoint, path, progress_only=True)
            if (
                any(row.progress is not None for row in self._sessions.values())
                or len(self._sessions) + len(loaded._sessions) > self._limit
                or self._allocated + loaded._allocated > _MAX_ALLOCATED
                or not self._sessions.keys().isdisjoint(loaded._sessions)
            ):
                raise SessionError("cannot merge dormant sessions")
            self._sessions.update(loaded._sessions)
            self._allocated += loaded._allocated
            self._generation = loaded._generation
            self._path = path
            loop = asyncio.get_running_loop()

            def report_change() -> None:
                # The transition is committed. A failed observer must not hide
                # its result, particularly a new handle returned by resume().
                try:
                    notify()
                except (Exception, asyncio.CancelledError) as exc:
                    loop.call_exception_handler({
                        "message": f"Session progress callback failed ({type(exc).__name__})"
                    })

            self._on_change = report_change

    def _snapshot(self) -> dict:
        self._tick()
        rows = []
        durable = set()
        if self._on_change:
            # Include ancestors required for reauthorisation, never siblings.
            for row in reversed(self._sessions.values()):
                if row.progress is not None or row.info.session_id in durable:
                    durable.add(row.info.session_id)
                    if row.info.parent_id:
                        durable.add(row.info.parent_id)
        for row in self._sessions.values():
            if self._on_change and row.info.session_id not in durable:
                continue
            info = row.info
            rows.append(
                {
                    "id": info.session_id,
                    "kind": info.kind,
                    "parent": info.parent_id,
                    "revision": info.revision,
                    "status": info.status,
                    "priority": info.priority,
                    "temporary": info.deadline is not None or row.preemptible,
                    "max_bytes": info.max_bytes,
                    "progress": row.progress.decode()
                    if row.progress is not None
                    else None,
                }
            )
        state = {"version": 1, "sessions": rows}
        if self._on_change:
            state["scope"] = "progress"
        return state

    def _restore(self, state: dict) -> None:
        if (
            state.keys() != {"version", "sessions"}
            or type(state["version"]) is not int
            or state["version"] != 1
            or type(state["sessions"]) is not list
            or len(state["sessions"]) > self._limit
        ):
            raise session_store.CheckpointError(
                "unknown schema or session limit exceeded"
            )
        keys = {
            "id",
            "kind",
            "parent",
            "revision",
            "status",
            "priority",
            "temporary",
            "max_bytes",
            "progress",
        }
        for data in state["sessions"]:
            if type(data) is not dict or data.keys() != keys:
                raise session_store.CheckpointError("invalid session fields")
            sid = _identifier(data["id"])
            parent_id = data["parent"]
            if parent_id is not None:
                _identifier(parent_id)
            parent = self._sessions.get(parent_id)
            status = data["status"]
            priority = _integer(data["priority"], 0, 100)
            limit = _integer(data["max_bytes"], 2, 65536)
            revision = _integer(data["revision"], 0, 2**63 - 1)
            if (
                sid in self._sessions
                or (parent_id and not parent)
                or type(status) is not str
                or status not in (_TERMINAL | {"active", "paused"})
                or type(data["temporary"]) is not bool
                or (
                    parent
                    and (
                        priority == 100
                        or priority > parent.info.priority
                        or limit > parent.info.max_bytes
                    )
                )
            ):
                raise session_store.CheckpointError("invalid session tree")
            if status not in _TERMINAL:
                if data["temporary"] or (parent and parent.info.status in _TERMINAL):
                    status = "expired"
                else:
                    status = "paused"
                revision += 1
            info = SessionInfo(
                sid,
                _identifier(data["kind"]),
                parent_id,
                revision,
                status,
                priority,
                None,
                limit,
            )
            row = _Session(info, SessionHandle(sid), frozenset())
            progress = data["progress"]
            if progress is not None:
                if type(progress) is not str or len(progress) > limit:
                    raise session_store.CheckpointError("invalid progress")
                row.progress = _encode(json.loads(progress), limit)
            self._allocated += limit
            if self._allocated > _MAX_ALLOCATED:
                raise session_store.CheckpointError("checkpoint exceeds role budget")
            self._sessions[sid] = row

    async def save(self, path: str | Path) -> int:
        """Wait for an atomic durable checkpoint. Never call from the audio path."""
        async with self._save_lock:
            path = Path(path).absolute()
            if self._path is not None and self._path != path:
                raise session_store.CheckpointError("checkpoint path changed")
            snapshot = self._snapshot()
            task = asyncio.create_task(
                asyncio.to_thread(
                    session_store.save,
                    path,
                    self.role_id,
                    self._generation,
                    snapshot,
                )
            )
            # Cancelling the awaiting task cannot stop SQLite in another thread.
            # Retain ownership until its commit status is known.
            cancelled = await _settle(task)
            try:
                self._generation = task.result()
            except Exception as exc:
                if cancelled is not None:
                    raise cancelled from exc
                raise
            self._path = path
            if cancelled is not None:
                raise cancelled
            return self._generation

    @classmethod
    async def load(cls, path: str | Path, *, role_id: str, **options) -> SessionKernel:
        """Only return fully validated state. No live handles or grants survive."""
        kernel = cls(role_id, **options)
        kernel._path = Path(path).absolute()
        await asyncio.to_thread(kernel._load_checkpoint, kernel._path)
        return kernel

    def _load_checkpoint(self, path: Path, *, progress_only: bool = False) -> None:
        # This instance has not yet been exposed to the event loop.
        self._generation, snapshot = session_store.load(path, self.role_id)
        if snapshot is not None:
            if progress_only and snapshot.pop("scope", None) != "progress":
                raise session_store.CheckpointError("expected progress checkpoint")
            try:
                self._restore(snapshot)
            except (ValueError, RecursionError):
                raise session_store.CheckpointError(
                    "invalid session checkpoint state"
                ) from None
