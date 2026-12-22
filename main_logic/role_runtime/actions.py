"""Local admission and short-lived receipts for one role's actions.

The role loop claims synchronously before starting an effect. Only pass opaque
request IDs, never user text or tool arguments. Producers retain their own
delivery, cancellation, and retry rules.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from weakref import WeakValueDictionary

from . import settings
from .runtime import RoleRuntime, SessionScope, get_runtime, unavailable

_log = logging.getLogger(__name__)
_SUPPRESS_REPLAY = {"done", "accepted", "unknown"}
_RECEIPTS = 64
_TTL = 60.0


def user_input_idle(manager) -> bool:
    """Observe user speech synchronously. The caller owns playback and reply arbitration."""
    try:
        session = getattr(manager, "session", None)
        if getattr(session, "_client_vad_active", False) is True:
            return False
        route = getattr(manager, "_asr_route_mode", None)
        if route == "native":
            # Local onset can precede server VAD. Ignore markers from an older connection.
            if getattr(session, "_audio_in_buffer", False) is True:
                return False
            if (getattr(session, "_voice_handoff_input_open", False) is True
                    and getattr(session, "_voice_handoff_input_generation", None)
                    == getattr(session, "_connection_generation", None)):
                return False
        active = getattr(manager, "_independent_asr_user_turn_active", None)
        if route == "independent" and not callable(active):
            return False
        return not (callable(active) and active() is True)
    except Exception:
        return False


class _Claims:
    """Only explicit request IDs participate in cross-ticket deduplication."""

    def __init__(self):
        self.pending = WeakValueDictionary()
        self.recent = OrderedDict()
        self.session = None
        self.epoch = None

    def reserve(self, ticket: Ticket, key: str) -> bool:
        owner = ticket.owner
        epoch = None
        if ticket.scope != "role":
            if self.session is None or not self.session.current(
                owner, owner.input_revision, ticket.generation, allow_start=True,
            ):
                self.session = SessionScope(owner)
                self.epoch = object()
            epoch = self.epoch
        request = (ticket.generation, epoch, ticket.capability, key)
        if request in self.pending or self.recent.get(request, 0) > time.monotonic():
            return False
        self.pending[request] = ticket
        ticket._reservation = (self, request)
        return True

    def release(self, request, *, remember: bool) -> None:
        del self.pending[request]
        if remember:
            self.recent[request] = time.monotonic() + _TTL
            self.recent.move_to_end(request)
            if len(self.recent) > _RECEIPTS:
                self.recent.popitem(last=False)


class Ticket:
    """Capture before yielding. Recheck allowed() before first visible output."""

    def __init__(self, manager, owner: RoleRuntime | None, capability, source, scope):
        self.owner = owner
        self.capability = capability
        self.source = source
        self.scope = scope
        self.generation = owner.reload_generation if owner else getattr(manager, "_reload_generation", 0)
        self._manager = manager
        self._revision = owner.input_revision if owner else None
        self._session = SessionScope(owner) if owner and scope != "role" else None
        # A particular opening or reminder rendering expires with the activity.
        # The underlying scheduled reminder survives as a role-scoped promise.
        self._tracks_work = source == "ambient" or (source == "reminder" and scope == "turn")
        self.work = owner.component("work") if owner and self._tracks_work else None
        self._work_revision = getattr(self.work, "revision", None)
        self._claimed = False
        self._reservation = None
        self._finished = unavailable(manager)

    def current(self) -> bool:
        if self._finished or unavailable(self._manager):
            return False
        owner = self.owner
        if owner is None:
            # Legacy managers have no turn clock or registered components.
            return getattr(self._manager, "_reload_generation", 0) == self.generation
        if self._tracks_work and (
            owner.component("work") is not self.work
            or getattr(self.work, "revision", None) != self._work_revision
        ):
            return False
        if self._session is None:
            return owner.current() and owner.reload_generation == self.generation
        revision = self._revision if self.scope == "turn" else owner.input_revision
        return self._session.current(owner, revision, self.generation, allow_start=True)

    def initiative(self) -> str | None:
        """Return a veto, a leisure opening level, or None for unmetered actions."""
        if not self.current():
            return "quiet"
        if self.owner is None or self.source not in ("ambient", "activity"):
            return None
        work = self.work if self.source == "ambient" else self.owner.component("work")
        if work is None:
            return None
        view = work.read()
        if view["quiet"]:
            return "quiet"
        if self.source == "activity":
            return None
        # Nothing ends "play with me" once it is said. By default a running game
        # or video already holds back openings, so the request alone must not.
        open_modes = (None, "leisure") if settings.full_enabled() else (None, "leisure", "game")
        if view["mode"] not in open_modes or view["initiative"] == "quiet":
            return "quiet"
        return view["initiative"] if view["mode"] == "leisure" else None

    def allowed(self) -> bool:
        return self.initiative() != "quiet"

    def can_speak(self) -> bool:
        """Recheck local user input, including onset before the next turn exists.

        The caller still owns playback and reply arbitration. A general queue
        release check here would also veto an activity's own output.
        """
        return self.allowed() and (not settings.enabled() or user_input_idle(self._manager))

    def claim(self, key: str | None = None) -> bool:
        if self._claimed or not self.allowed():
            return False
        if key and self.owner is not None:
            claims = self.owner.component("actions") or self.owner.attach("actions", _Claims())
            if not claims.reserve(self, key):
                return False
        self._claimed = True
        return True

    def finish(self, outcome: str) -> None:
        """Release this claim. Unknown delivery suppresses replay without implying success."""
        if self._reservation is not None:
            claims, request = self._reservation
            claims.release(request, remember=outcome in _SUPPRESS_REPLAY)
            self._reservation = None
        self._finished = True


def capture(manager, capability: str, *, source="user", scope="turn") -> Ticket:
    """Select lifetime independently of source. Use role for cross-session promises."""
    if source not in ("user", "ambient", "activity", "reminder", "result"):
        raise ValueError("unknown action source")
    if scope not in ("turn", "session", "role"):
        raise ValueError("unknown action scope")
    if not isinstance(capability, str) or not capability.strip():
        raise ValueError("missing capability")
    try:
        owner = get_runtime(manager) if settings.enabled() else None
    except Exception:
        # Failed installation is not a legacy manager. Deny this attempt even
        # if the next independent request successfully installs the runtime.
        _log.warning("Role runtime unavailable during action capture")
        ticket = Ticket(manager, None, capability, source, scope)
        ticket.finish("failed")
        return ticket
    return Ticket(manager, owner, capability, source, scope)
