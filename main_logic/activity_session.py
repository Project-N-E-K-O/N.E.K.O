"""Single-writer, role-local activity sessions with silent reads.

One slot belongs to one role and purpose. A host admits an already authorised
source, then writers keep its binding across awaits. Rebinding revokes earlier
writers and observations without losing the session. A reader gets only the
projection published by this activity, never a transcript or a model handle.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import Generic, Hashable, TypeVar

T = TypeVar("T")
_revisions = count(1)


@dataclass(eq=False, frozen=True, slots=True)
class Session:
    """Identity survives a connection change. Equal keys alone confer no rights."""

    key: Hashable


@dataclass(eq=False, frozen=True, slots=True)
class Binding:
    """Current permission to publish or read for this role, purpose and source."""

    session: Session


class SessionSlot(Generic[T]):
    """One active branch. Calls are synchronous on the owning event loop."""

    def __init__(self) -> None:
        self._session: Session | None = None
        self._binding: Binding | None = None
        self._value: T | None = None
        self._revision: int | None = None

    def lookup(self) -> Binding | None:
        return self._binding

    def fork(self, key: Hashable, *, rebind: bool = False) -> Binding:
        """Find or resume a session. A different key replaces the old branch."""
        if self._session is None or self._session.key != key:
            self._session = Session(key)
            self._value = None
            self._binding = None
        if self._binding is None or rebind:
            self._binding = Binding(self._session)
            self._revision = next(_revisions)
        return self._binding

    def publish(self, owner: Binding, value: T) -> bool:
        if owner is None or owner is not self._binding:
            return False
        self._value = value
        self._revision = next(_revisions)
        return True

    @property
    def revision(self) -> int | None:
        """An opaque stamp safe to capture in a reply without pinning data."""
        return self._revision

    def read(self, owner: Binding | None) -> T | None:
        """Borrow a projection. Adapters must copy mutable values before exposing them."""
        if owner is None or owner is not self._binding:
            return None
        return self._value

    def detach(self, owner: Binding) -> bool:
        """Revoke the source and forget its facts. Keep only the resume key."""
        if owner is None or owner is not self._binding:
            return False
        self._binding = None
        self._revision = None
        self._value = None
        return True
