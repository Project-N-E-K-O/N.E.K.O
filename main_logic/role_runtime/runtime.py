"""One manager-owned role runtime, independent of provider reconnects."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from typing import Literal, TypeVar
from weakref import ref

from . import composition, settings
from .sessions import SessionError, SessionKernel

_ROOT = frozenset({"fork", "publish", "read", "share"})
_retiring: set[asyncio.Task] = set()
_log = logging.getLogger(__name__)
_T = TypeVar("_T")


def _retired(manager) -> bool:
    return any(getattr(manager, flag, False) is True for flag in ("_manager_shutdown", "_role_runtime_retired"))


def _reloading(manager) -> bool:
    return getattr(manager, "_reload_pending", False) is True


def unavailable(manager) -> bool:
    """An interrupted role must not fall back to an unscoped proactive turn."""
    return _retired(manager) or _reloading(manager)


def _identity(manager) -> str | None:
    if not settings.enabled() or _retired(manager):
        return None
    from .window import unique_uid

    return unique_uid(getattr(manager, "character_basic_config", None), getattr(manager, "lanlan_name", None))


class SessionScope:
    """Check a role's input, reload and underlying session before using local work."""

    __slots__ = ("_session",)
    _EXPIRED = object()

    def __init__(self, owner: RoleRuntime):
        self._session = self._hold(getattr(owner.manager, "session", None))

    @staticmethod
    def _hold(session):
        if session is None:
            return None
        try:
            return ref(session)
        except TypeError:
            # Lightweight stand-ins can lack weakref support. Keep identity, never an id.
            return session

    def current(
        self, owner: RoleRuntime, revision: int, reload_generation: int, *, allow_start: bool = False,
        voice_tool: Callable[[], bool] | None = None,
    ) -> bool:
        if (self._session is self._EXPIRED or not owner.current()
                or owner.reload_generation != reload_generation):
            return False
        # A read-only query or a failed action's status may follow a scoped
        # transcript with proof of the original voice owner. Never revive
        # work after an intervening unscoped input.
        if voice_tool is not None:
            if owner._last_unscoped_input > revision or voice_tool() is not True:
                return False
        elif owner.input_revision != revision:
            return False

        active = getattr(owner.manager, "session", None)
        if self._session is None and allow_start and active is not None:
            # An opening may precede the first session. Bind once, when it appears.
            self._session = self._hold(active)
        original = self._session
        if isinstance(original, ref):
            if active is not None and original() is active:
                return True
        elif original is active:
            return True
        # Restoring the same object cannot revive work already observed as stale.
        self._session = self._EXPIRED
        return False


class FirstSessionScope:
    """An idle shelf may bind its first session, even if it opens between reads."""

    __slots__ = ("_scope", "_end_marker", "_latest_start")

    def __init__(self, owner: RoleRuntime):
        self._scope = SessionScope(owner)
        self._end_marker = owner._session_end_marker
        generation = getattr(owner.manager, "_session_generation", 0)
        self._latest_start = generation + (getattr(owner.manager, "session", None) is None)

    def current(self, owner: RoleRuntime, revision: int, reload_generation: int) -> bool:
        return (
            owner._session_end_marker is self._end_marker
            and getattr(owner.manager, "_session_generation", 0) <= self._latest_start
            and self._scope.current(owner, revision, reload_generation, allow_start=True)
        )


class RoleRuntime:
    """Own the role's root and the features explicitly installed on this manager."""

    def __init__(self, manager, uid: str):
        self.manager = manager
        self.closed = False
        self.kernel = SessionKernel(uid)
        self.root = self.kernel.create("expression", permissions=_ROOT, priority=100, max_bytes=8192)
        self._input_revision = 0
        self._last_unscoped_input = 0
        self._direct_input_revision = 0
        self._session_end_marker = object()
        self._last_ended_session = None
        self._components: dict[str, object] = {}
        self._closing: asyncio.Task | None = None

    @property
    def input_revision(self) -> int:
        return self._input_revision

    @property
    def direct_input_revision(self) -> int:
        """Last input claimed directly by a route, independent of native transcripts."""
        return self._direct_input_revision

    @property
    def reload_generation(self) -> int:
        """Identify a reload even if it finished between two checks of this role."""
        return getattr(self.manager, "_reload_generation", 0)

    def _attached(self) -> bool:
        return (not self.closed and getattr(self.manager, "_role_runtime", None) is self
                and _identity(self.manager) == self.kernel.role_id)

    def current(self) -> bool:
        return self._attached() and not _reloading(self.manager)

    def attach(self, key: str, component: _T) -> _T:
        if not self.current():
            raise RuntimeError("Retired role runtime")
        if (not isinstance(key, str) or not key.strip() or component is None
                or key in self._components or any(item is component for item in self._components.values())):
            raise ValueError("Expected a new component and a unique role key")
        self._components[key] = component
        return component

    def component(self, key: str):
        return self._components.get(key) if self.current() else None

    def _notify(self, event: str, *args) -> None:
        for item in reversed(tuple(self._components.values())):
            if self.closed and event != "revoke":
                break
            try:
                callback = getattr(item, event, None)
                if callback is not None:
                    callback(*args)
            except Exception:
                _log.warning("Role component %s failed", event)

    def revoke(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._notify("revoke")
        with suppress(SessionError):
            self.kernel.destroy(self.root)

    async def _finalize(self) -> None:
        try:
            for item in reversed(tuple(self._components.values())):
                try:
                    close = getattr(item, "aclose", None)
                    if close is not None:
                        await close()
                except Exception:
                    _log.warning("Role component cleanup failed")
        finally:
            self._components.clear()

    def _start_close(self) -> asyncio.Task | None:
        if self._closing is None and self._components:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                # Failed installations lose the active slot so a retry can
                # proceed. Keep them on this manager until a loop can drain them.
                if not isinstance(getattr(self.manager, "_deferred_role_closes", None), set):
                    self.manager._deferred_role_closes = set()
                self.manager._deferred_role_closes.add(self)
                return None
            self._closing = loop.create_task(self._finalize(), name="neko-role-close")
            deferred = getattr(self.manager, "_deferred_role_closes", None)
            if isinstance(deferred, set):
                deferred.discard(self)
                if not deferred:
                    del self.manager._deferred_role_closes
            _retiring.add(self._closing)
            self._closing.add_done_callback(_retiring.discard)
        return self._closing

    async def aclose(self) -> None:
        self.revoke()
        if (task := self._start_close()) is not None:
            await asyncio.shield(task)


def _resume_closes(manager) -> None:
    deferred = getattr(manager, "_deferred_role_closes", None)
    if not isinstance(deferred, set):
        return
    for owner in tuple(deferred):
        if owner._start_close() is None:
            # Still synchronous. Leave the rest for the next async entry.
            break


def get_runtime(manager) -> RoleRuntime | None:
    _resume_closes(manager)
    owner = getattr(manager, "_role_runtime", None)
    if isinstance(owner, RoleRuntime):
        if not owner._attached():
            retire(manager)
            return None
        # A temporary reload pauses access without tearing down the role.
        return None if _reloading(manager) else owner
    uid = _identity(manager)
    if uid is None or _reloading(manager):
        return None
    manager._role_runtime = owner = RoleRuntime(manager, uid)
    try:
        composition.install(owner)
    except BaseException:
        owner.revoke()
        owner._start_close()
        if getattr(manager, "_role_runtime", None) is owner:
            del manager._role_runtime
        raise
    return owner


def interrupt(
    manager, *, source: Literal["direct", "synthetic", "transcript", "scoped_transcript"] = "direct",
) -> None:
    """Cancel stale role work without allocating a runtime or waiting for cleanup."""
    owner = getattr(manager, "_role_runtime", None)
    if isinstance(owner, RoleRuntime) and owner.current():
        owner._input_revision += 1
        if source == "direct":
            owner._direct_input_revision = owner._input_revision
        if source != "scoped_transcript":
            owner._last_unscoped_input = owner._input_revision
        owner._notify("interrupt")


def session_ended(manager, session) -> None:
    """Release session-bound state even while a temporary reload pauses access."""
    owner = getattr(manager, "_role_runtime", None)
    if isinstance(owner, RoleRuntime):
        # Replacement advances the manager generation *before* retiring the
        # old client. Deduplicate retries by client identity instead. Ignore
        # a late retirement while a different client owns the live slot.
        active = getattr(manager, "session", None)
        if session is not None and (active is None or active is session):
            last = owner._last_ended_session
            if (last() if isinstance(last, ref) else last) is not session:
                owner._last_ended_session = SessionScope._hold(session)
                owner._session_end_marker = object()
        owner._notify("session_ended", session)


def retire(manager) -> None:
    """Permanently fence this manager before a replacement is published."""
    manager._role_runtime_retired = True
    _resume_closes(manager)
    owner = getattr(manager, "_role_runtime", None)
    if isinstance(owner, RoleRuntime):
        owner.revoke()
        owner._start_close()


def begin_shutdown(managers) -> None:
    for manager in managers:
        retire(manager)


async def close_all(managers) -> None:
    begin_shutdown(managers)
    if _retiring:
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(_retiring)))
