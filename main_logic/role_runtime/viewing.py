"""One role's local viewing state. Never project captions or prepared remarks."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from weakref import WeakSet

from main_logic.media_session import Evidence, MediaSession, Playback

# The built-in scene reports every five seconds. Its sparse observations
# describe the last known position, never the caption clock.
_POSITION_TTL = 7.5
_FOLLOW_UP_SECONDS = 15.0
# These are optional zero-latency projections only. The semantic offer
# captures all live readers regardless of the wording or input language.
_POSITION = re.compile(
    r"(?:我们|我們|刚才|剛才|现在|現在|视频|影片|这个视频|這個影片|这段视频|這段影片){0,3}"
    r"(?:看到哪(?:儿|裡|里)?了?|播(?:放)?到哪(?:儿|裡|里)?了?|播(?:放)?到第几秒了?)"
    r"|where are we|where (?:are we|were we) in (?:the|this) video", re.I,
)
_QUIP = re.compile(
    r"(?:你|刚才|剛才|刚刚|剛剛){0,2}(?:为什么|為什麼|怎么|怎麼)(?:要|会|會)?"
    r"(?:这么|這麼|那样|那樣|这样|這樣)(?:说|說|吐槽)"
    r"|(?:你)?(?:刚才|剛才|刚刚|剛剛)(?:说|說|吐槽)(?:了)?(?:什么|什麼)"
    r"|(?:你)?(?:刚才|剛才)?那句(?:吐槽|话|話)?(?:是)?(?:什么|什麼)意思"
    r"|why did you (?:just )?say that", re.I,
)


@dataclass(frozen=True, slots=True, repr=False)
class _Shown:
    player: Playback
    line: str
    revision: int
    expires: float


class Invitation:
    """One text invitation on this controller and this running session."""

    # Pending previews share the single desktop selector. A new invitation
    # invalidates their choice, never the already playing role or its video.
    _previews: WeakSet[asyncio.Event] = WeakSet()

    def watch_selection(self):
        changed = asyncio.Event()
        self._previews.add(changed)
        return changed

    def __init__(self, owner):
        from .settings import browser_extension

        self.owner = owner
        self.controller = getattr(owner.manager, "websocket", None)
        self.session = getattr(owner.manager, "session", None)
        self.generation = owner.reload_generation
        self.extension = browser_extension()
        self.role = owner.manager.lanlan_name
        self.identifier = uuid.uuid4().hex
        self.retired = asyncio.Event()
        self.expires = time.monotonic() + 60
        for changed in tuple(self._previews):
            changed.set()

    def current(self):
        from .settings import browser_extension

        manager = self.owner.manager
        return (
            self.owner.current() and self.owner.reload_generation == self.generation
            and manager.lanlan_name == self.role
            and self.controller is not None and self.controller is getattr(manager, "websocket", None)
            and self.session is not None and self.session is getattr(manager, "session", None)
            and self.extension and self.extension == browser_extension()
        )


class Viewing:
    """A new selection replaces the previous one, regardless of the source."""

    def __init__(self, owner, *, clock=time.monotonic):
        self.owner = owner
        self._clock = clock
        self.media = MediaSession(clock=clock)
        self._watch: str | None = None
        self._ended_at: float | None = None
        self._replay_confirmed_at: float | None = None
        self._position: tuple[float, str, float] | None = None
        self._shown: _Shown | None = None
        self.unregister = None
        self.invitation = self.browser = None
        self._invited_at = None
        self._selection = 0
        self._receipt = None
        self._browser_choice = self._browser_observed = 0

    def invite(self, turn):
        """An invitation offers a selector. It cannot start sharing."""
        from .settings import browser_extension

        if (turn.owner is not self.owner or turn.source != "text" or not turn.current()
                or self._invited_at == turn.revision or not browser_extension()):
            return
        self.stop_sharing()
        self._invited_at = turn.revision
        self.invitation = Invitation(self.owner)

    @property
    def selection(self):
        """Opaque version for async decisions, including reselecting the same movie."""
        return self._selection

    def withdraw_invitation(self):
        self._selection += 1
        if self.invitation is not None:
            self.invitation.retired.set()
            self.invitation = None

    def stop_sharing(self):
        self.withdraw_invitation()
        if self.browser is not None:
            self.browser.close()

    def session_ended(self, session):
        if ((self.browser is not None and self.browser.session is session)
                or (self.invitation is not None and self.invitation.session is session)):
            self.stop_sharing()

    def _reset(self):
        self.stop_sharing()
        self.clear_local_source()

    def clear_local_source(self, identifier: str | None = None):
        """Retire only local playback. An ending report is not a new selection."""
        self._selection += 1
        self._watch = identifier
        self._ended_at = self._replay_confirmed_at = self._position = self._shown = None
        self.media.clear()

    def revoke(self):
        self._reset()
        if self.unregister is not None:
            self.unregister()
            self.unregister = None

    def interrupt(self):
        self.media.interrupt()
        if self.browser is not None:
            self.browser.interrupt()
        if self._shown and self._shown.revision + 1 != self.owner.input_revision:
            self._shown = None

    def accept_browser(self, browser):
        """Confirmation supersedes older choices, but is not yet playback."""
        self.withdraw_invitation()
        self._browser_choice += 1
        self.browser = browser

    def browser_started(self):
        """Keep the last takeover even after the browser stops sharing."""
        self._browser_observed = self._browser_choice
        self.clear_local_source()

    def selection_snapshot(self) -> tuple[int, Invitation | None]:
        return self._browser_choice, self.invitation

    def selected(self, identifier: str, *, started: tuple[int, Invitation | None] | None = None) -> bool:
        """Return false only when newer browser playback superseded this pick."""
        choice, invitation = started if started is not None else self.selection_snapshot()
        if self._browser_observed > choice:
            return False
        if not self.owner.current():
            return True  # standalone playback remains available without a role
        if self.invitation is invitation:
            self.withdraw_invitation()
        if self.browser is not None and self._browser_choice == choice:
            self.browser.close()
        # A newer invitation or ready channel can still be declined. Keep
        # this local movie until the browser's first actual playback sample.
        self.clear_local_source(identifier)
        return True

    def record(self, identifier: str, kind: str, position: float, observed: float):
        """After record_watch succeeds. Ignore stale writes and unconfirmed audio."""
        if not self.owner.current() or not identifier or self._watch != identifier:
            return
        if self._position is not None and observed < self._position[0]:
            return
        if self._ended_at is not None and observed < self._ended_at:
            return
        if kind == "exit":
            self.clear_local_source()
        elif kind == "ended":
            # Replay reuses the watch ID. A trailing progress event is not a replay.
            self.clear_local_source(identifier)
            self._ended_at = observed
        elif kind in {"play", "pause", "seek", "progress", "rate"}:
            if self._ended_at is not None and (kind != "play" or observed <= self._ended_at):
                return
            if self._replay_confirmed_at is not None and observed < self._replay_confirmed_at:
                return
            if math.isfinite(position) and 0 <= position <= 86400:
                self._replay_confirmed_at = None
                if self._ended_at is not None:
                    now = self._clock()
                    if now - observed >= _POSITION_TTL:
                        # A successful slow play confirms replay, but its position
                        # and updates in flight before confirmation cannot answer.
                        self._replay_confirmed_at = now
                self._ended_at = None
                self._position = (observed, kind, position)

    def captions(self, *, position_s=0.0, rate=1.0) -> Playback:
        """Start an already selected local caption stream, not a caption source."""
        if not self.owner.current():
            raise RuntimeError("Viewing has ended")
        self._reset()
        return self.media.share(captions=True, position_s=position_s, rate=rate)

    def offer(self, player: Playback, evidence: Evidence, line: str) -> Callable[[], bool] | None:
        """Return the presentation callback. An offer is not a receipt."""
        if (not self.owner.current() or not isinstance(line, str)
                or not 0 < len(line) <= 32 or not line.isprintable() or not line.strip()
                or not self.media.claim(player, evidence)):
            return None
        shown = _Shown(player, line, self.owner.input_revision, self._clock() + _FOLLOW_UP_SECONDS)

        def displayed() -> bool:
            if (not self.owner.current() or self.owner.input_revision != shown.revision
                    or self._clock() >= shown.expires or not self.media.receipt(player, evidence)):
                return False
            self._shown = shown
            return True

        return displayed

    def prepare(self, turn):
        """Preload a likely fact for an immediate reply, never classify an action."""
        if turn.owner is not self.owner or not turn.can_read_advice or not turn.current():
            return None
        text = turn.text.strip().rstrip("？?！!。").strip()
        if turn.source == "text" and self._invited_at != turn.revision:
            from main_logic import desk_intent

            intent = desk_intent.parse(turn.text)
            if intent == "watch":
                self.invite(turn)
            elif intent in desk_intent.MODE_INTENTS:
                self.stop_sharing()
        if len(text) > 64:
            return None
        if text == "/neko replay" or _QUIP.fullmatch(text):
            return self.reader(turn, "viewing_replay")
        if _POSITION.fullmatch(text):
            return self.reader(turn, "viewing_position")
        return None

    def reader(self, turn, action, *, card=False):
        if turn.owner is not self.owner or not turn.current():
            return None
        read = self._fact(turn, action)
        # An expired projection cannot trigger a decision. This probe does not
        # claim the receipt; delivery checks it again against the current turn.
        if read is None or (card and read() is None):
            return None

        from main_logic.omni_offline_client._turn_context import AdviceProjection

        def claim(available):
            # Reading to build the offer never consumes a fact. Once the
            # ordinary answer has read it, a late card must not repeat it.
            key = turn.revision, action
            if self._receipt and self._receipt[:2] == key and (card or self._receipt[2]):
                return None
            if (turn.current() and (value := read()) and len(value.encode("utf-8")) <= available
                    and turn.current()):
                self._receipt = (*key, card)
                return value
            return None

        return AdviceProjection(claim)

    def _fact(self, turn, action):
        if action == "viewing_replay":
            if self.browser is not None:
                return self.browser.follow_up(turn)
            if self._shown is None:
                return None
            shown = self._shown
            if shown.revision + 1 != turn.revision:
                return None

            def read():
                if (not turn.current() or self._shown is not shown
                        or self._clock() >= shown.expires or not self.media.read(shown.player)):
                    return None
                return _context(last_displayed_video_quip=shown.line, scope="personal_reaction_only")

            return read
        if action == "viewing_position" and self._position is not None and self._replay_confirmed_at is None:
            sample = self._position

            def position():
                observed, kind, seconds = sample
                if (not turn.current() or self._position is not sample
                        or self._clock() - observed >= _POSITION_TTL):
                    return None
                return _context(last_reported_video_position_s=seconds, event=kind,
                                scope="last_reported_position_only")

            return position
        return None


def _context(**fields) -> str:
    return json.dumps({"character_activity": {**fields, "plot_evidence": "unavailable"}},
                      ensure_ascii=False, separators=(",", ":"))
