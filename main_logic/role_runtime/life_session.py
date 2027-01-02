"""Role-local studio lifetime. Only the hobby ledger persists work across restarts."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ..hobby_ledger import WORK_SECONDS, Work
from .sessions import SessionBusy, SessionError, SessionHandle, SessionInfo

_GRANTS = frozenset({"progress"})


class LifeSession:
    """One progress-only root, used synchronously on the role's event loop."""

    def __init__(self, owner):
        self._owner = owner
        self._kernel = owner.kernel
        self._handle: SessionHandle | None = None
        self._state: SessionInfo | None = None
        self._revoked = False

    def ended(self) -> bool:
        """External changes end this visit. A temporary owner reload does not."""
        return (
            self._revoked or self._owner.kernel is not self._kernel
            or self._handle is not None and self._kernel.query(self._handle) != self._state
        )

    def active(self) -> bool:
        return (
            self._state is not None and self._state.status == "active"
            and self._owner.current() and not self.ended()
        )

    def start(self) -> bool:
        """Admit a new visit or resume only this studio's own pause."""
        if not self._owner.current() or self.ended():
            return False
        try:
            if self._handle is None:
                if any(row.kind == "life" and row.parent_id is None for row in self._kernel.list_sessions()):
                    return False
                # The lowest priority cannot displace even a disposable leaf.
                self._handle = self._kernel.create("life", permissions=_GRANTS, priority=0, max_bytes=128)
            elif self._state.status == "paused":
                self._handle = self._kernel.resume(self._handle, permissions=_GRANTS)
            else:
                return True
        except SessionBusy:
            return False
        self._state = self._kernel.query(self._handle)
        return True

    @contextmanager
    def watch_visit(self) -> Iterator[Callable[[], bool]]:
        """Bind one automatic ledger visit to the active revision before it waits for a lock."""
        if not self.active():
            yield lambda: False
            return
        changed = self._kernel.watch_revision(self._handle, self._state.revision)
        try:
            # The worker can observe invalidation immediately. Subscription,
            # kernel access and cancellation stay on the owner event loop.
            yield lambda: not changed.done()
        finally:
            changed.cancel()

    def record(self, work: Work) -> bool:
        """Mirror a settled selection. Never use this reference to credit time."""
        if (
            not self.active() or not isinstance(work, Work)
            or type(work.id) is not str or len(work.id) != 32
            or any(c not in "0123456789abcdef" for c in work.id)
            or type(work.selection) is not int or work.selection < 0
            or type(work.seconds) not in (int, float) or not 0 <= work.seconds <= WORK_SECONDS
        ):
            return False
        progress = {
            "work_id": work.id, "selection": work.selection,
            "stage": work.stage, "seconds": work.seconds,
        }
        previous = self._kernel.progress(self._handle)
        if previous == progress:
            return True
        # Switching away and back gives the same work a new selection.
        if previous and (
            work.selection < previous["selection"]
            or work.selection == previous["selection"]
            and (work.id != previous["work_id"] or work.seconds < previous["seconds"])
        ):
            return False
        try:
            self._kernel.record_progress(self._handle, progress, expected_revision=self._state.revision)
        except SessionError:
            return False
        self._state = self._kernel.query(self._handle)
        return True

    def pause(self) -> None:
        if self._state is not None and self._state.status == "active" and not self.ended():
            self._kernel.pause(self._handle)
            self._state = self._kernel.query(self._handle)

    def revoke(self) -> None:
        if self._revoked:
            return
        self._revoked = True
        if self._handle is not None and self._kernel.query(self._handle) is not None:
            self._kernel.destroy(self._handle)
