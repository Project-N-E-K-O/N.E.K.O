# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Per-session event-driven state machine.

This module gathers the various "who owns the current turn" signals previously
scattered across ``LLMSessionManager`` / ``OmniOfflineClient``
(``current_speech_id`` rotation, ``session._is_responding``,
``_proactive_expected_sid`` contextvar, ``last_user_activity_time``) into a
single-point state machine. Goals:

1. The proactive-chat pipeline's phase1/phase2 can poll
   ``is_proactive_preempted(claim_token)`` at **zero cost** (O(1) read, no lock)
   — even checking between every LLM chunk introduces no observable overhead.
2. Signals like "user takes over" / "AI starts replying" are published as
   events; consumers (TTS worker, logging, frontend sync) can subscribe instead
   of reading multiple fields directly.
3. Independent per-catgirl instances (extensible to per-catgirl+user later),
   with no state interference between them.

Stage 2 extends the state machine with ``TurnPlaybackState`` (per-turn speech
IDs, TTS done ledger, and voice wrap-up hold) and ``ConnectionLifecycleState``
(active/ready/hot-swap/startup flags plus loop-safe latch and generation
signals), accessed synchronously so callers holding ``LLMSessionManager.lock``
preserve ``CORE_LOCK_NO_AWAIT`` atomicity.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import defaultdict
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Awaitable, Callable, Optional, Union


class TurnOwner(Enum):
    """Who owns the current turn."""

    NONE = "none"
    USER = "user"          # User is typing / AI is replying to the user
    PROACTIVE = "proactive"  # Held by the proactive conversation pipeline


class ProactivePhase(Enum):
    """Current proactive-chat phase (the realtime text trigger bypasses this pipeline)."""

    IDLE = "idle"
    PHASE1 = "phase1"            # fetch + unified LLM
    PHASE2 = "phase2"            # astream → TTS
    COMMITTING = "committing"    # Inside finish_proactive_delivery


class CognitionMode(Enum):
    """How hard the companion is thinking *right now* (docs/design/focus-truename-mode.md).

    Orthogonal to ``TurnOwner`` / ``ProactivePhase`` (which track *who owns
    the turn*). ``REGULAR`` is the everyday 90% light-hearted baseline
    (thinking globally disabled). ``FOCUS`` is the signal-triggered,
    user-invisible "thinking-on + stronger model" state that delivers the
    10% "arrival" moment. ``TRUE_NAME`` is the v2 destructive tier
    (persona/memory rewrite + sub-model dispatch) — declared here for
    boundary clarity but not driven by any v1 transition.
    """

    REGULAR = "regular"
    FOCUS = "focus"
    TRUE_NAME = "true_name"   # v2 — no v1 transition reaches this


class SessionEvent(Enum):
    """Write-path events. Emitters go through ``fire()``; the read path only reads state fields."""

    USER_INPUT = "user_input"                  # sid rotation triggered by new user input
    USER_ACTIVITY = "user_activity"            # User activity that does not rotate sid (transcript, etc.)
    PROACTIVE_START = "proactive_start"        # Enter phase1
    PROACTIVE_CLAIM = "proactive_claim"        # prepare creates the sid and formally claims the turn
    PROACTIVE_PHASE2 = "proactive_phase2"      # Enter streaming TTS
    PROACTIVE_COMMITTING = "proactive_committing"  # Enter finish_proactive_delivery
    PROACTIVE_DONE = "proactive_done"          # Proactive conversation exits (success / pass / abort)
    FOCUS_ENTER = "focus_enter"                # REGULAR → FOCUS (enter Focus)
    FOCUS_EXIT = "focus_exit"                  # FOCUS → REGULAR (exit Focus, with episode slice location)
    TURN_ROTATED = "turn_rotated"              # Stage 2: speech_id rotated
    TTS_DONE_QUEUED = "tts_done_queued"        # Stage 2: TTS completion sentinel queued
    HOT_SWAP_BEGIN = "hot_swap_begin"          # Stage 2: hot swap imminent / initiated
    HOT_SWAP_END = "hot_swap_end"              # Stage 2: hot swap completed or aborted
    SESSION_ACTIVATED = "session_activated"    # Stage 2: session activated
    SESSION_DEACTIVATED = "session_deactivated"  # Stage 2: session deactivated


Subscriber = Callable[[SessionEvent, dict], Union[None, Awaitable[None]]]


class _LoopSafeLatch:
    """Level-triggered boolean latch safe across pytest event-loop switches.

    Supports ``initial_set=True`` (required by ``start_settled_event`` when
    ``starting_session_count == 0``). Keys per-loop ``asyncio.Event`` entries
    via ``weakref.WeakKeyDictionary`` (never ``id(loop)``, which CPython can
    reuse after a closed loop is collected) and skips closed loops.
    """

    def __init__(self, *, initial_set: bool = False) -> None:
        self._is_set: bool = bool(initial_set)
        self._events: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Event
        ] = weakref.WeakKeyDictionary()

    def _live_events(self) -> list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]:
        live: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        closed: list[asyncio.AbstractEventLoop] = []
        for loop, ev in list(self._events.items()):
            if loop.is_closed():
                closed.append(loop)
            else:
                live.append((loop, ev))
        for loop in closed:
            self._events.pop(loop, None)
        return live

    def set(self) -> None:
        self._is_set = True
        for _loop, ev in self._live_events():
            ev.set()

    def clear(self) -> None:
        self._is_set = False
        for _loop, ev in self._live_events():
            ev.clear()

    def is_set(self) -> bool:
        return self._is_set

    async def wait(self) -> None:
        if self._is_set:
            return
        loop = asyncio.get_running_loop()
        self._live_events()
        ev = self._events.get(loop)
        if ev is None:
            ev = asyncio.Event()
            self._events[loop] = ev
        if self._is_set:
            ev.set()
            return
        await ev.wait()


class _GenerationSignal:
    """Generation-based notification signal with zero lost-wakeup race.

    Replaces ``set(); clear()`` pulse patterns for ``lifecycle_changed`` and
    ``turn_idle``: callers snapshot ``gen = signal.generation``, re-check their
    predicate, and ``await signal.wait_change(gen)`` (returns immediately if
    ``signal.generation != gen``). Keys waiters by weak loop reference rather
    than ``id(loop)`` and ignores closed loops.
    """

    def __init__(self) -> None:
        self._generation: int = 0
        self._waiters: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Event
        ] = weakref.WeakKeyDictionary()

    @property
    def generation(self) -> int:
        return self._generation

    def notify(self) -> int:
        self._generation += 1
        old = list(self._waiters.items())
        self._waiters.clear()
        for loop, ev in old:
            if not loop.is_closed():
                ev.set()
        return self._generation

    async def wait_change(self, seen_generation: int) -> int:
        if self._generation != seen_generation:
            return self._generation
        loop = asyncio.get_running_loop()
        for existing_loop in list(self._waiters.keys()):
            if existing_loop.is_closed():
                self._waiters.pop(existing_loop, None)
        ev = self._waiters.get(loop)
        if ev is None:
            ev = asyncio.Event()
            self._waiters[loop] = ev
        if self._generation != seen_generation:
            return self._generation
        await ev.wait()
        return self._generation


@dataclass
class TurnPlaybackState:
    """Single source of truth for per-turn speech and TTS completion flags.

    Mutated ONLY synchronously (never holds an await) so callers holding
    ``LLMSessionManager.lock`` preserve ``CORE_LOCK_NO_AWAIT`` atomicity.
    """

    current_speech_id: Optional[str] = None
    assistant_turn_speech_id: Optional[str] = None
    tts_done_queued_for_turn: bool = False
    tts_done_pending_until_ready: bool = False
    voice_turn_wrap_up_hold: Optional[str] = None
    speech_generation: int = 0

    def rotate_speech(
        self,
        new_speech_id: Optional[str],
        *,
        assistant_initiated: bool = False,
        reset_tts_done: bool = True,
    ) -> int:
        self.current_speech_id = new_speech_id
        self.speech_generation += 1
        if assistant_initiated:
            self.assistant_turn_speech_id = new_speech_id
        if reset_tts_done:
            self.tts_done_queued_for_turn = False
            self.tts_done_pending_until_ready = False
        return self.speech_generation

    def reset_tts_done(self) -> None:
        self.tts_done_queued_for_turn = False
        self.tts_done_pending_until_ready = False

    def mark_tts_done_queued(self) -> None:
        self.tts_done_queued_for_turn = True
        self.tts_done_pending_until_ready = False

    def mark_tts_done_pending(self) -> None:
        self.tts_done_pending_until_ready = True

    def set_tts_done_flags(
        self,
        *,
        queued: Optional[bool] = None,
        pending: Optional[bool] = None,
    ) -> None:
        if queued is not None:
            self.tts_done_queued_for_turn = bool(queued)
        if pending is not None:
            self.tts_done_pending_until_ready = bool(pending)

    def set_voice_turn_wrap_up_hold(self, turn_id: Optional[str]) -> None:
        self.voice_turn_wrap_up_hold = turn_id


@dataclass
class ConnectionLifecycleState:
    """Single source of truth for session readiness, hot-swap, and start-settle waits."""

    is_active: bool = False
    session_ready: bool = False
    is_hot_swap_imminent: bool = False
    starting_session_count: int = 0
    starting_input_mode: Optional[str] = None
    user_session_abandon_epoch: int = 0
    lifecycle_generation: int = 0

    # Level latch: MUST initialize set=True because starting_session_count starts at 0.
    start_settled_event: _LoopSafeLatch = field(
        default_factory=lambda: _LoopSafeLatch(initial_set=True)
    )
    # Generation signals: zero lost-wakeup race (no set()+clear() pulse).
    lifecycle_changed: _GenerationSignal = field(default_factory=_GenerationSignal)
    turn_idle: _GenerationSignal = field(default_factory=_GenerationSignal)

    def _bump_lifecycle(self) -> None:
        self.lifecycle_generation += 1
        self.lifecycle_changed.notify()

    def set_active(self, active: bool) -> None:
        next_val = bool(active)
        if self.is_active != next_val:
            self.is_active = next_val
            self._bump_lifecycle()
            if not next_val:
                self.turn_idle.notify()

    def set_session_ready(self, ready: bool) -> None:
        next_val = bool(ready)
        if self.session_ready != next_val:
            self.session_ready = next_val
            self._bump_lifecycle()

    def set_hot_swap_imminent(self, imminent: bool) -> None:
        next_val = bool(imminent)
        if self.is_hot_swap_imminent != next_val:
            self.is_hot_swap_imminent = next_val
            self._bump_lifecycle()

    def set_starting_session_count(self, count: int) -> None:
        next_val = int(count)
        changed = self.starting_session_count != next_val
        self.starting_session_count = next_val
        if next_val > 0:
            self.start_settled_event.clear()
        else:
            self.start_settled_event.set()
        if changed:
            self._bump_lifecycle()

    def set_starting_input_mode(self, mode: Optional[str]) -> None:
        if self.starting_input_mode != mode:
            self.starting_input_mode = mode
            self._bump_lifecycle()

    def begin_start(
        self,
        input_mode: Optional[str],
        *,
        count: Optional[int] = None,
    ) -> None:
        next_count = (
            int(count) if count is not None else self.starting_session_count + 1
        )
        changed = (
            self.starting_session_count != next_count
            or self.starting_input_mode != input_mode
        )
        self.starting_session_count = next_count
        self.starting_input_mode = input_mode
        if next_count > 0:
            self.start_settled_event.clear()
        else:
            self.start_settled_event.set()
        if changed:
            self._bump_lifecycle()

    def end_start(self, *, reset_count: bool = False) -> None:
        next_count = 0 if reset_count else max(0, self.starting_session_count - 1)
        next_mode = None if next_count == 0 else self.starting_input_mode
        changed = (
            self.starting_session_count != next_count
            or self.starting_input_mode != next_mode
        )
        self.starting_session_count = next_count
        self.starting_input_mode = next_mode
        if next_count > 0:
            self.start_settled_event.clear()
        else:
            self.start_settled_event.set()
        if changed:
            self._bump_lifecycle()

    def set_user_session_abandon_epoch(self, epoch: int) -> None:
        next_val = int(epoch)
        if self.user_session_abandon_epoch != next_val:
            self.user_session_abandon_epoch = next_val
            self._bump_lifecycle()

    def bump_user_session_abandon_epoch(self) -> int:
        self.user_session_abandon_epoch += 1
        self._bump_lifecycle()
        return self.user_session_abandon_epoch


def session_reply_in_progress(session: Any) -> bool:
    """Whether ``session`` has a reply that a proactive turn must not start over.

    The single "a reply is in progress" check behind every proactive gate and
    behind ``OmniOfflineClient.has_reply_in_progress`` (which is what makes
    ``prompt_ephemeral`` decline). ``_is_responding`` is all a realtime
    session has. An offline reply is also in progress while a guard has paused
    it (between a discarded attempt and its retry or recovered sentence the
    flag is down, the generation still live) and while it waits on its
    completion. A gate that let a proactive turn through then would rotate the
    speech id under that reply, and ``prompt_ephemeral`` would decline anyway.

    Deliberately narrower than ``OmniOfflineClient.is_idle``: a reply call that
    is only still returning (a cancelled reply finishing its tool handler, or
    a completion callback) holds no reply here, so a callback queued during a
    turn is not held back by it. Generation fields count only as ints, so a
    test double that auto-creates attributes reads as not replying.
    """
    if session is None:
        return False
    if getattr(session, "_is_responding", False):
        return True
    return isinstance(
        getattr(session, "_active_response_generation", None), int
    ) or isinstance(getattr(session, "_completion_pending_generation", None), int)


def conversation_busy(manager: Any) -> bool:
    """Whether ``manager``'s conversation must keep its current prompt for now.

    Busy while the manager is starting, a reply is in progress, voice is
    playing, or a proactive turn is past ``IDLE``. Chat sync defers applying a
    remote character profile (and memory edits of synced chats) while this
    holds. ``None`` is not busy.
    """
    state = getattr(manager, "state", None)
    # The existing state machine owns streaming/playback; a connected idle
    # session alone is not a reason to defer settings indefinitely.
    return bool(manager and (getattr(manager, "is_starting", False)
                             or session_reply_in_progress(getattr(manager, "session", None))
                             or getattr(manager, "_is_voice_playing", lambda: False)()
                             or getattr(state, "phase", ProactivePhase.IDLE) is not ProactivePhase.IDLE))


@dataclass
class SessionStateMachine:
    """Event-driven state machine for a single ``(lanlan_name, user)`` session.

    The write path (``fire``) holds ``_write_lock``; the read path
    (``is_proactive_preempted``, ``can_start_proactive``, ``snapshot``) only reads
    fields, with no locks and no awaits. Emitters may fire from any async context;
    subscriber callbacks are dispatched asynchronously after apply, without blocking
    the event flow.
    """

    lanlan_name: str
    owner: TurnOwner = TurnOwner.NONE
    phase: ProactivePhase = ProactivePhase.IDLE
    proactive_sid: Optional[str] = None
    proactive_round_id: Optional[str] = None
    user_sid: Optional[str] = None
    last_user_activity: float = 0.0
    _preempted: bool = False
    # ── Focus mode (docs/design/focus-truename-mode.md) ───────────────────
    # ``mode`` is read on the O(1) lock-free path (callers building the LLM
    # check ``sm.mode is CognitionMode.FOCUS`` before deciding thinking-on).
    # The hysteresis counters are mutated only inside ``update_focus`` under
    # ``_write_lock``.
    mode: CognitionMode = CognitionMode.REGULAR
    _focus_episode_id: Optional[str] = None
    _focus_episode_started_at: float = 0.0
    _focus_turn_count: int = 0
    _focus_charge: float = 0.0  # leaky accumulator: charge*retention + score each scored turn
    _focus_charge_at: float = 0.0  # wall-clock (time.time()) of last charge change, for time decay
    # ── Stage 2: turn playback & connection lifecycle state ───────────────
    turn: TurnPlaybackState = field(default_factory=TurnPlaybackState)
    lifecycle: ConnectionLifecycleState = field(default_factory=ConnectionLifecycleState)
    _subscribers: "dict[Union[SessionEvent, str], list[Subscriber]]" = field(
        default_factory=lambda: defaultdict(list)
    )
    _write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    # ── Synchronous Stage 2 helpers (safe inside LLMSessionManager.lock) ──
    def rotate_speech_sync(
        self,
        new_speech_id: Optional[str],
        *,
        assistant_initiated: bool = False,
        reset_tts_done: bool = True,
    ) -> int:
        """Synchronously rotate ``current_speech_id`` and associated TTS flags."""
        return self.turn.rotate_speech(
            new_speech_id,
            assistant_initiated=assistant_initiated,
            reset_tts_done=reset_tts_done,
        )

    def reset_tts_done_sync(self) -> None:
        """Synchronously clear both per-turn TTS completion flags."""
        self.turn.reset_tts_done()

    def mark_tts_done_queued_sync(self) -> None:
        """Synchronously mark the TTS completion sentinel as queued."""
        self.turn.mark_tts_done_queued()

    def mark_tts_done_pending_sync(self) -> None:
        """Synchronously mark the TTS completion sentinel as pending readiness."""
        self.turn.mark_tts_done_pending()

    def set_tts_done_flags_sync(
        self,
        *,
        queued: Optional[bool] = None,
        pending: Optional[bool] = None,
    ) -> None:
        """Synchronously update individual TTS completion flags."""
        self.turn.set_tts_done_flags(queued=queued, pending=pending)

    def set_voice_turn_wrap_up_hold_sync(self, turn_id: Optional[str]) -> None:
        """Synchronously set or clear the voice-turn wrap-up hold."""
        self.turn.set_voice_turn_wrap_up_hold(turn_id)

    def set_session_active_sync(self, active: bool) -> None:
        """Synchronously update ``lifecycle.is_active`` and lifecycle signals."""
        self.lifecycle.set_active(active)

    def set_session_ready_sync(self, ready: bool) -> None:
        """Synchronously update ``lifecycle.session_ready`` and lifecycle signals."""
        self.lifecycle.set_session_ready(ready)

    def set_hot_swap_imminent_sync(self, imminent: bool) -> None:
        """Synchronously update ``lifecycle.is_hot_swap_imminent`` and signals."""
        self.lifecycle.set_hot_swap_imminent(imminent)

    def begin_session_start_sync(
        self,
        input_mode: Optional[str],
        *,
        count: Optional[int] = None,
    ) -> None:
        """Synchronously enter or increment the starting-session window."""
        self.lifecycle.begin_start(input_mode, count=count)

    def end_session_start_sync(self, *, reset_count: bool = False) -> None:
        """Synchronously decrement or clear the starting-session window."""
        self.lifecycle.end_start(reset_count=reset_count)

    def bump_user_session_abandon_epoch_sync(self) -> int:
        """Synchronously increment the user session abandonment epoch."""
        return self.lifecycle.bump_user_session_abandon_epoch()

    def notify_turn_idle_sync(self) -> int:
        """Synchronously notify waiters that a turn became idle."""
        return self.lifecycle.turn_idle.notify()

    # ── Read path (O(1), hot path) ────────────────────────────────────────
    def is_proactive_preempted(self, claim_token: Optional[str] = None) -> bool:
        """Whether the proactive-chat path should abort immediately.

        Args:
            claim_token: the sid snapshotted at the start of the calling section.
                - Pass ``None`` before phase1 has claimed; only the sticky preempt
                  flag is checked then.
                - From phase2 onward, pass the sid issued by
                  ``prepare_proactive_delivery``.

        Rules:
            1) ``_preempted`` sticky flag — flipped to True as soon as a USER_INPUT
               event is recorded during any proactive phase, until ``PROACTIVE_DONE``
               clears it.
            2) ``claim_token`` is non-None and differs from the current
               ``proactive_sid`` — defensive fallback; normally the sticky flag has
               already fired first.
        """
        if self._preempted:
            return True
        if claim_token is not None:
            # proactive_sid may be None (started but not yet claimed); do not report a mismatch then
            if self.proactive_sid is not None and self.proactive_sid != claim_token:
                return True
        return False

    def mark_user_input_preempt(self) -> None:
        """Synchronously flip the ``_preempted`` sticky flag (only while proactive is in an active phase).

        Used by sid-rotation paths such as ``handle_new_message`` / ``stream_text`` to
        atomically raise the preempt flag inside the same critical section that holds
        ``self.lock`` (the lock protecting ``current_speech_id``). Otherwise the
        following race holds:

        T1 holds self.lock, writes the new user sid → releases the lock → goes to
           await fire(USER_INPUT) …
        T2 grabs self.lock exactly in this window (via the in-lock preempt re-check
           of prepare_proactive_delivery), sees ``_preempted=False``, proceeds, and
           overwrites the freshly written user sid with the proactive sid — every
           chunk/TTS of the user's reply this turn now carries the wrong sid.

        This method does not take ``_write_lock``: a synchronous boolean write plus a
        read-only check needs no cross-coroutine synchronization, and this lets the
        caller complete "write sid + flip flag" as one step inside ``self.lock``
        without awaiting. The full ``SessionEvent.USER_INPUT`` must still be fired
        outside the lock to update owner/user_sid/last_user_activity and dispatch
        subscribers.
        """
        if self.phase in _PROACTIVE_ACTIVE_PHASES:
            self._preempted = True

    async def reset(self, *, force: bool = False) -> None:
        """Teardown hook: reset the SM to its initial state, clearing any leaked proactive residue.

        ``LLMSessionManager`` reuses the same SM instance across multiple
        ``start_session()`` / ``end_session()`` calls. If the previous proactive run
        was in PHASE1/PHASE2 when the WebSocket dropped unexpectedly and
        ``PROACTIVE_DONE`` never fired, ``phase`` and ``_preempted`` would stick into
        the next session, making ``can_start_proactive`` return False forever. This
        method is called by ``_init_renew_status`` to guarantee a clean SM for the
        new session.

        ``_subscribers`` and ``last_user_activity`` are preserved — the former are
        application-level hooks that should not be blown away for no reason, and the
        latter is monotonically increasing across sessions and has diagnostic value.

        Args:
            force: if ``False`` (default), this method is a **no-op** while proactive
                is in an active phase (PHASE1/PHASE2/COMMITTING); the active proactive
                run is responsible for its own ``PROACTIVE_DONE`` cleanup — this
                protects ``prepare_proactive_delivery`` from being wrongly cleared in
                certain concurrent scenarios (e.g. sporadic error recovery during
                auto-start). If ``True``, **forcibly** reset everything regardless of
                the current phase. Real session teardown (WS disconnect,
                ``end_session``) must use ``force=True`` — otherwise phase/preempt
                leaks from a stuck active proactive would block the next round's
                ``can_start_proactive``.
        """
        async with self._write_lock:
            if not force and self.phase in _PROACTIVE_ACTIVE_PHASES:
                # An active proactive run handles its own PROACTIVE_DONE cleanup; skip it here
                return
            self.owner = TurnOwner.NONE
            self.phase = ProactivePhase.IDLE
            self.proactive_sid = None
            self.proactive_round_id = None
            self.user_sid = None
            self._preempted = False
            # Focus is session-scoped: a new session always starts REGULAR
            # (restart / teardown never restores an elevated mode).
            self._clear_focus_state()
            self.lifecycle.turn_idle.notify()

    def can_start_proactive(self, session: Any = None) -> bool:
        """Whether a new proactive-chat round can start (used as the entry-point 409 pre-check).

        Args:
            session: optional, the current session (OmniOfflineClient /
                OmniRealtimeClient). If provided and a reply is in progress on it
                (``session_reply_in_progress``), proactive should be refused.
                This consolidates the checks that used to read session fields directly
                in the router into the SM.

        Returns False in two cases:
            - phase != IDLE (another proactive round is running / committing)
            - a reply is in progress on ``session`` (``session_reply_in_progress``:
              ``_is_responding``, or an offline reply guard-paused or waiting on
              its completion)

        Note: we do **not** reject based on ``owner == USER``. After USER_INPUT flips
        owner to USER there is no AI_RESPONSE_END event to reset it (that migration
        was not done in Stage 2); gating on owner == USER here would permanently 409
        every proactive after the user's first message. owner is currently only used
        for sticky-preempt semantics, not for gating.
        """
        if self.phase is not ProactivePhase.IDLE:
            return False
        if session_reply_in_progress(session):
            return False
        return True

    async def try_start_proactive(self, session: Any = None, *, round_id: str | None = None) -> bool:
        """Atomic "check + claim": only flips ``IDLE → PHASE1`` when ``can_start_proactive``
        returns True, avoiding the TOCTOU window between two lock-free checks that
        would let two concurrent proactive paths enter PHASE1 simultaneously.

        Returns True if this call won turn ownership (PHASE1 is set and subscribers
        have received ``PROACTIVE_START``); returns False if another proactive path
        got there first or a reply is in progress on ``session``
        (``session_reply_in_progress``), in which case the caller should
        return 409 directly (no need to fire ``PROACTIVE_DONE``, since
        ``PROACTIVE_START`` was never emitted).
        """
        async with self._write_lock:
            if self.phase is not ProactivePhase.IDLE:
                return False
            if session_reply_in_progress(session):
                return False
            self._apply(SessionEvent.PROACTIVE_START, {"round_id": round_id})
            snap_subs = list(self._subscribers.get(SessionEvent.PROACTIVE_START, ())) + list(
                self._subscribers.get(_WILDCARD, ())
            )

        _dispatch_subscribers(snap_subs, SessionEvent.PROACTIVE_START, {})
        return True

    # ── Focus mode ────────────────────────────────────────────────────────
    async def update_focus(
        self, score: float, *, topic_changed: bool = False,
        retention_override: float | None = None,
        count_turn: bool = True,
    ) -> CognitionMode:
        """Apply one Focus hysteresis tick for a just-scored turn; return the resulting mode.

        Called once per turn by BOTH trigger paths. The INLINE path
        (``stream_text``, a real user message) feeds the ``FocusScorer`` score
        ∈ [0, 1] and is the ONLY path that can raise the charge / enter Focus.
        The IDLE path (``proactive_chat``) feeds ``score=0`` with
        ``retention_override`` set to the slower idle retention: a proactive
        turn never props Focus up, it only lets an active episode cool down a
        notch. Drives the ``REGULAR ⇄ FOCUS`` transition with asymmetric
        thresholds + a hard turn cap (``config.FOCUS_*``). ``topic_changed=True``
        forces an immediate exit regardless of score.

        ``retention_override`` (when not None) replaces ``FOCUS_CHARGE_RETENTION``
        for this tick only — used by the idle cooldown so proactive turns decay
        the charge more slowly than inline turns.

        The transition itself is a pure function (``_focus_decide``); this
        method only wires config thresholds, mutates state under
        ``_write_lock``, and dispatches ``FOCUS_ENTER`` / ``FOCUS_EXIT``
        outside the lock. Returns the post-tick ``mode`` so the caller can
        immediately build the LLM thinking-on (FOCUS) or off (REGULAR).

        ``count_turn=False`` (idle cooldown) decays the charge without spending
        a ``FOCUS_HARD_CAP_TURNS`` slot — the cap bounds real inline turns, not
        proactive cooldown ticks.

        ``FOCUS_EXIT`` carries ``episode_id`` + ``episode_started_at`` so a
        future memory-side subscriber can slice the emotional episode out of
        recent history and run the additive maintenance batch (deferred; see
        docs/design/focus-truename-mode.md).
        """
        th = _focus_thresholds_from_config()
        if retention_override is not None:
            th = replace(th, retention=float(retention_override))
        emit_event: Optional[SessionEvent] = None
        emit_payload: dict = {}
        snap_subs: "list[Subscriber]" = []
        async with self._write_lock:
            if not th.enabled:
                # Master switch off: clear ALL focus residue unconditionally —
                # not just when mode==FOCUS. The leaky accumulator can sit in
                # REGULAR with _focus_charge just under the enter bar; if the
                # flag is flipped off there, leaving the charge frozen would let
                # an unrelated mild cue enter Focus on stale pre-disable evidence
                # once re-enabled. _clear_focus_state is idempotent when already
                # clean.
                self._clear_focus_state()
                return self.mode

            # Double decay, time component: bleed the charge for the wall-clock
            # seconds since it last changed, BEFORE this turn's retention+score.
            # Lazy (no ticker) — silence between turns still ages the charge, and
            # the frontend extrapolates the same curve for a smooth glow.
            now = time.time()
            if self._focus_charge > 0.0 and self._focus_charge_at > 0.0:
                self._focus_charge = _decay_charge_over_time(
                    self._focus_charge, now - self._focus_charge_at, th,
                )
            self._focus_charge_at = now

            decision = _focus_decide(
                mode=self.mode,
                focus_turn_count=self._focus_turn_count,
                charge=self._focus_charge,
                score=score,
                topic_changed=topic_changed,
                th=th,
                count_turn=count_turn,
            )
            if decision.action is _FocusAction.ENTER:
                self.mode = CognitionMode.FOCUS
                self._focus_episode_id = f"{self.lanlan_name}-{int(time.time() * 1000)}"
                self._focus_episode_started_at = time.time()
                self._focus_turn_count = decision.turn_count
                self._focus_charge = decision.charge
                emit_event = SessionEvent.FOCUS_ENTER
                emit_payload = {"episode_id": self._focus_episode_id, "score": score,
                                "charge": decision.charge}
            elif decision.action is _FocusAction.EXIT:
                emit_event = SessionEvent.FOCUS_EXIT
                emit_payload = {
                    "episode_id": self._focus_episode_id,
                    "episode_started_at": self._focus_episode_started_at,
                    "reason": decision.reason,
                    "turns": self._focus_turn_count,
                }
                self._clear_focus_state()
            else:  # STAY — update accumulator only, no transition event
                self._focus_turn_count = decision.turn_count
                self._focus_charge = decision.charge

            if emit_event is not None:
                snap_subs = list(self._subscribers.get(emit_event, ())) + list(
                    self._subscribers.get(_WILDCARD, ())
                )
            result_mode = self.mode

        if emit_event is not None:
            _dispatch_subscribers(snap_subs, emit_event, emit_payload)
        return result_mode

    async def clear_focus(self) -> None:
        """Drop all Focus state to the REGULAR baseline WITHOUT emitting FOCUS_EXIT.

        For lifecycle resets where the conversation context itself is wiped
        (e.g. repetition recovery clears ``_conversation_history``): the
        emotional episode's evidence is gone, so charge / mode / turn count must
        not carry into the emptied conversation. No ``FOCUS_EXIT`` is fired
        because there is no coherent episode to hand to memory synthesis — this
        mirrors ``reset``, which also clears Focus silently. (The disabled /
        privacy gates use ``update_focus`` instead, which self-clears too.)
        """
        async with self._write_lock:
            self._clear_focus_state()

    def _clear_focus_state(self) -> None:
        """Reset all Focus fields to the REGULAR baseline. Caller holds ``_write_lock``."""
        self.mode = CognitionMode.REGULAR
        self._focus_episode_id = None
        self._focus_episode_started_at = 0.0
        self._focus_turn_count = 0
        self._focus_charge = 0.0
        self._focus_charge_at = 0.0

    def snapshot(self) -> dict:
        """Consistent snapshot for logging / diagnostics."""
        return {
            "lanlan_name": self.lanlan_name,
            "owner": self.owner.value,
            "phase": self.phase.value,
            "proactive_sid": self.proactive_sid,
            "user_sid": self.user_sid,
            "preempted": self._preempted,
            "last_user_activity": self.last_user_activity,
            "mode": self.mode.value,
            "focus_turn_count": self._focus_turn_count,
            "focus_charge": round(self._focus_charge, 3),
            "focus_charge_at": self._focus_charge_at,
            "focus_episode_id": self._focus_episode_id,
            "current_speech_id": self.turn.current_speech_id,
            "assistant_turn_speech_id": self.turn.assistant_turn_speech_id,
            "tts_done_queued_for_turn": self.turn.tts_done_queued_for_turn,
            "tts_done_pending_until_ready": self.turn.tts_done_pending_until_ready,
            "voice_turn_wrap_up_hold": self.turn.voice_turn_wrap_up_hold,
            "speech_generation": self.turn.speech_generation,
            "is_active": self.lifecycle.is_active,
            "session_ready": self.lifecycle.session_ready,
            "is_hot_swap_imminent": self.lifecycle.is_hot_swap_imminent,
            "starting_session_count": self.lifecycle.starting_session_count,
            "starting_input_mode": self.lifecycle.starting_input_mode,
            "user_session_abandon_epoch": self.lifecycle.user_session_abandon_epoch,
            "lifecycle_generation": self.lifecycle.lifecycle_generation,
        }

    # ── Write path ─────────────────────────────────────────────────────────
    async def fire(self, event: SessionEvent, **payload: Any) -> None:
        """Fire an event; applied inside ``_write_lock``, then dispatched to subscribers asynchronously outside the lock.

        The state subscribers observe after apply is guaranteed to be the
        "post-event" state.
        """
        async with self._write_lock:
            # Check ownership under the same lock as the transition. A retired
            # HTTP task must not claim, advance or finish a replacement round.
            if (
                event in {
                    SessionEvent.PROACTIVE_CLAIM, SessionEvent.PROACTIVE_PHASE2,
                    SessionEvent.PROACTIVE_COMMITTING, SessionEvent.PROACTIVE_DONE,
                }
                and payload.get("round_id") is not None
                and payload["round_id"] != self.proactive_round_id
            ):
                return
            self._apply(event, payload)
            snap_subs = list(self._subscribers.get(event, ())) + list(
                self._subscribers.get(_WILDCARD, ())
            )

        _dispatch_subscribers(snap_subs, event, payload)

    def _apply(self, event: SessionEvent, payload: dict) -> None:
        """Internal state transition. Caller already holds ``_write_lock``."""
        if event is SessionEvent.USER_INPUT:
            # USER_INPUT during any proactive phase causes a sticky preemption
            if self.phase in _PROACTIVE_ACTIVE_PHASES:
                self._preempted = True
            self.owner = TurnOwner.USER
            self.user_sid = payload.get("sid")
            self.last_user_activity = time.time()

        elif event is SessionEvent.USER_ACTIVITY:
            self.last_user_activity = time.time()
            # Do not rotate owner / sid for silent signals such as voice transcripts

        elif event is SessionEvent.PROACTIVE_START:
            # Enter phase1: clear the sticky flag and switch owner to proactive
            self._preempted = False
            self.owner = TurnOwner.PROACTIVE
            self.phase = ProactivePhase.PHASE1
            self.proactive_sid = None
            self.proactive_round_id = payload.get("round_id")

        elif event is SessionEvent.PROACTIVE_CLAIM:
            # Claim sid only while the proactive path is still active; otherwise discard it (it was preempted)
            sid = payload.get("sid")
            if self.phase is ProactivePhase.PHASE1 and not self._preempted:
                self.proactive_sid = sid

        elif event is SessionEvent.PROACTIVE_PHASE2:
            if self.phase is ProactivePhase.PHASE1:
                self.phase = ProactivePhase.PHASE2

        elif event is SessionEvent.PROACTIVE_COMMITTING:
            if self.phase is ProactivePhase.PHASE2:
                self.phase = ProactivePhase.COMMITTING

        elif event is SessionEvent.PROACTIVE_DONE:
            # Clear the proactive half; owner is determined by the latest event — if USER_INPUT preempted it mid-run,
            # owner is already USER, so this event clears only the phase and does not overwrite owner.
            self.phase = ProactivePhase.IDLE
            self.proactive_sid = None
            self.proactive_round_id = None
            self._preempted = False
            if self.owner is TurnOwner.PROACTIVE:
                self.owner = TurnOwner.NONE
            self.lifecycle.turn_idle.notify()

        elif event is SessionEvent.TURN_ROTATED:
            if "sid" in payload and payload["sid"] != self.turn.current_speech_id:
                self.turn.rotate_speech(
                    payload["sid"],
                    assistant_initiated=bool(payload.get("assistant_initiated", False)),
                    reset_tts_done=bool(payload.get("reset_tts_done", True)),
                )

        elif event is SessionEvent.TTS_DONE_QUEUED:
            self.turn.mark_tts_done_queued()

        elif event is SessionEvent.HOT_SWAP_BEGIN:
            self.lifecycle.set_hot_swap_imminent(True)

        elif event is SessionEvent.HOT_SWAP_END:
            self.lifecycle.set_hot_swap_imminent(False)

        elif event is SessionEvent.SESSION_ACTIVATED:
            self.lifecycle.set_active(True)

        elif event is SessionEvent.SESSION_DEACTIVATED:
            self.lifecycle.set_active(False)

    # ── Subscription ───────────────────────────────────────────────────────
    def subscribe(self, event: Optional[SessionEvent], cb: Subscriber) -> None:
        """Subscribe to events; ``event=None`` means subscribe to all."""
        key = _WILDCARD if event is None else event
        self._subscribers[key].append(cb)

    def unsubscribe(self, event: Optional[SessionEvent], cb: Subscriber) -> None:
        key = _WILDCARD if event is None else event
        try:
            self._subscribers[key].remove(cb)
        except (KeyError, ValueError):
            # Idempotent unsubscribe: cancelling twice or cancelling an unregistered callback is a no-op
            return


def _dispatch_subscribers(
    subs: "list[Subscriber]",
    event: SessionEvent,
    payload: dict,
) -> None:
    """Unified subscriber dispatch: sync exceptions are swallowed silently; any returned
    awaitable (coroutine, Task, Future, custom awaitable) is wrapped via
    ``ensure_future`` with a done-callback attached, so Task/Future-type exceptions
    cannot bypass the swallowing logic and leak into the event loop.
    """
    for cb in subs:
        try:
            res = cb(event, payload)
        except Exception:
            # A subscriber's synchronous exception must not affect the event stream; subscribers handle their own logging/reporting
            continue
        if res is None:
            continue
        if asyncio.iscoroutine(res) or asyncio.isfuture(res) or hasattr(res, "__await__"):
            # ensure_future wraps a coroutine in a Task and returns a Future unchanged; for a custom
            # An awaitable is wrapped in a Task via __await__, so all three kinds can have a done-callback.
            try:
                fut = asyncio.ensure_future(res)
            except Exception:
                continue
            fut.add_done_callback(_swallow_subscriber_exc)


def _swallow_subscriber_exc(task: "asyncio.Task") -> None:
    """Silently swallow async subscriber exceptions (retrieve the result once to avoid the warning); subscribers are responsible for their own reporting.

    ``asyncio.CancelledError`` is a ``BaseException`` subclass and is not caught by
    ``except Exception``; on process shutdown / task-cancel paths, failing to catch it
    separately would let it bypass the done-callback and bubble up, triggering the
    "Task exception was never retrieved" warning.
    """
    try:
        task.result()
    except asyncio.CancelledError:
        return
    except Exception:
        # Intentionally swallow exceptions: prevent subscriber failures from bubbling up and polluting the event stream, and avoid spamming "Task exception was
        # never retrieved". Subscribers are responsible for logging inside their callbacks.
        return


# ── Focus hysteresis: pure transition core ──────────────────────────
# Kept as a free function (no SM state, no lock, no config import) so the
# REGULAR ⇄ FOCUS logic is unit-testable in isolation with explicit
# thresholds. ``SessionStateMachine.update_focus`` wires config + locking
# + event dispatch around it.

class _FocusAction(Enum):
    STAY = "stay"
    ENTER = "enter"
    EXIT = "exit"


@dataclass(frozen=True)
class FocusThresholds:
    """Snapshot of the Focus tuning knobs for one decision (from ``config.FOCUS_*``)."""

    enabled: bool
    retention: float       # leaky-accumulator retention per turn (0..1)
    enter: float           # charge >= enter ⇒ REGULAR → FOCUS (also "full activation")
    exit: float            # charge < exit (while FOCUS) ⇒ FOCUS → REGULAR
    hard_cap_turns: int
    cap: float = 1.0               # charge ceiling (enter is entry, climbs past it to cap)
    time_decay: float = 0.0        # per-second wall-clock decay while charge < enter
    time_decay_activated: float = 0.0  # per-second decay while charge >= enter (slower)


@dataclass(frozen=True)
class _FocusDecision:
    action: _FocusAction
    turn_count: int        # focus_turn_count to store if this decision is applied
    charge: float          # post-tick charge to store if this decision is applied
    reason: str = ""       # exit cause: "charge"/"topic_switch"/"hard_cap"/"decayed"


def _focus_decide(
    *,
    mode: CognitionMode,
    focus_turn_count: int,
    charge: float,
    score: float,
    topic_changed: bool,
    th: FocusThresholds,
    count_turn: bool = True,
) -> _FocusDecision:
    """Pure leaky-accumulator transition for one scored turn.

    Each turn integrates the score into a leaky charge:
    ``new_charge = clamp(charge * retention + score, 0, cap)``. ``score`` can be
    NEGATIVE (a positive/happy emotion votes Focus down), so the result is
    clamped at 0 — a good mood drains charge but never goes below empty; the
    ``cap`` (≥ ``enter``) lets sustained strong evidence climb past the entry bar
    for a brighter/longer glow. Entry: ``REGULAR`` + ``new_charge >= enter`` ⇒
    ENTER — scattered mild cues accumulate over several turns, one strong message
    enters at once. A ``topic_changed`` turn drops the old accumulator and reseeds
    from this turn's score alone. Exit while ``FOCUS``: explicit topic switch,
    hard turn cap, or ``new_charge < exit``. Otherwise STAY. ``TRUE_NAME`` (v2)
    inert. (Wall-clock time decay is applied separately in ``update_focus`` before
    this; see ``_decay_charge_over_time``.)

    The leak replaces the old "K consecutive low turns" streak, which a single
    noisy mid-score turn could reset and thereby stick focus on indefinitely.
    """
    if topic_changed:
        # An explicit subject switch ends the OLD emotional thread — no charge
        # leaks across the pivot. But the new topic may itself be vulnerable
        # ("对了，我撑不住了" / "btw I'm overwhelmed"), so the current turn's
        # score still seeds the new topic from a clean slate (a topic-switch
        # opener must not make Focus deaf to the new topic's own evidence).
        if mode is CognitionMode.FOCUS:
            # Pivot away from the active episode ends it; the new topic
            # re-accumulates from REGULAR starting next turn.
            return _FocusDecision(_FocusAction.EXIT, turn_count=0, charge=0.0, reason="topic_switch")
        new_charge = max(0.0, min(score, th.cap))
        if new_charge >= th.enter:
            return _FocusDecision(_FocusAction.ENTER, turn_count=1, charge=new_charge, reason="charge")
        return _FocusDecision(_FocusAction.STAY, turn_count=focus_turn_count, charge=new_charge)

    # score can be NEGATIVE now (a positive/happy emotion votes Focus down), so
    # clamp the accumulator at 0 — a good mood drains charge but never goes below empty.
    new_charge = max(0.0, min(charge * th.retention + score, th.cap))

    if mode is CognitionMode.REGULAR:
        if new_charge >= th.enter:
            return _FocusDecision(_FocusAction.ENTER, turn_count=1, charge=new_charge, reason="charge")
        return _FocusDecision(_FocusAction.STAY, turn_count=focus_turn_count, charge=new_charge)

    if mode is CognitionMode.FOCUS:
        if focus_turn_count >= th.hard_cap_turns:
            return _FocusDecision(_FocusAction.EXIT, turn_count=0, charge=0.0, reason="hard_cap")
        if new_charge < th.exit:
            return _FocusDecision(_FocusAction.EXIT, turn_count=0, charge=0.0, reason="decayed")
        # ``count_turn=False`` (idle cooldown) decays the charge WITHOUT spending
        # a hard-cap turn slot — the cap bounds real inline conversation turns,
        # not proactive cooldown ticks (a silent scheduler poll must not age the
        # episode toward the hard cap).
        return _FocusDecision(
            _FocusAction.STAY,
            turn_count=focus_turn_count + (1 if count_turn else 0),
            charge=new_charge,
        )

    # TRUE_NAME (v2) or any future mode — focus machine does not act.
    return _FocusDecision(_FocusAction.STAY, turn_count=focus_turn_count, charge=charge)


def _decay_charge_over_time(charge: float, elapsed_s: float, th: FocusThresholds) -> float:
    """Wall-clock time decay of the charge over ``elapsed_s`` seconds.

    The TIME component of the double decay (the per-turn ``retention`` in
    ``_focus_decide`` is the other). Floored at the "full activation" line
    (``enter``): once activated (charge >= enter) time decay can only bleed the
    charge DOWN TO ``enter`` at the slower ``time_decay_activated`` rate, never
    below — dropping out of activation requires a conversation turn (retention),
    not mere silence. Below ``enter`` the charge bleeds to 0 at the faster
    ``time_decay`` rate. Clamped — decay never raises charge.
    """
    if elapsed_s <= 0 or charge <= 0:
        return max(0.0, charge)
    if charge >= th.enter:
        if th.time_decay_activated <= 0:
            return charge
        return max(th.enter, charge - th.time_decay_activated * elapsed_s)
    if th.time_decay <= 0:
        return charge
    return max(0.0, charge - th.time_decay * elapsed_s)


def _focus_thresholds_from_config() -> FocusThresholds:
    """Read the live Focus knobs from ``config`` (call-time read so tests can monkeypatch)."""
    import config
    return FocusThresholds(
        enabled=bool(config.FOCUS_MODE_ENABLED),
        retention=float(config.FOCUS_CHARGE_RETENTION),
        enter=float(config.FOCUS_CHARGE_ENTER),
        exit=float(config.FOCUS_CHARGE_EXIT),
        hard_cap_turns=int(config.FOCUS_HARD_CAP_TURNS),
        cap=float(getattr(config, "FOCUS_CHARGE_CAP", 1.0)),
        time_decay=float(getattr(config, "FOCUS_TIME_DECAY_PER_SEC", 0.0)),
        time_decay_activated=float(getattr(config, "FOCUS_TIME_DECAY_PER_SEC_ACTIVATED", 0.0)),
    )


# Not exported externally — internal sentinel used for ``subscribe(None, ...)``
_WILDCARD = "__wildcard__"

# Set of phases where "proactive work is underway and should be preempted by USER_INPUT"
_PROACTIVE_ACTIVE_PHASES = frozenset(
    {ProactivePhase.PHASE1, ProactivePhase.PHASE2, ProactivePhase.COMMITTING}
)


# ── Stage 2 manager-bridge helpers (sync, safe under LLMSessionManager.lock) ──
# Mixins in ``main_logic/core`` call these helpers instead of bare attribute
# writes. On ``LLMSessionManager`` (which inherits ``SessionOwnershipMixin``),
# mutations go straight into ``SessionStateMachine.turn`` / ``.lifecycle``
# with pre-state tracking for ``__new__`` test doubles. On isolated single-mixin
# test harnesses that do not inherit ``SessionOwnershipMixin``, the helpers
# still mirror the state onto the harness so unit tests stay compatible.

def _resolve_manager_stage2_sm(manager: Any) -> tuple[SessionStateMachine | None, bool]:
    ensure = getattr(manager, "_ensure_stage2_state", None)
    if callable(ensure):
        return ensure(), True
    state = getattr(manager, "state", None)
    return (state if isinstance(state, SessionStateMachine) else None), False


def _record_pre_state_fields(manager: Any, *field_names: str) -> None:
    record = getattr(manager, "_record_pre_state_write", None)
    if callable(record):
        for name in field_names:
            record(name)


def rotate_manager_speech_id(
    manager: Any,
    new_speech_id: Optional[str],
    *,
    assistant_initiated: bool = False,
    reset_tts_done: bool = True,
) -> Optional[str]:
    """Synchronously rotate ``manager``'s speech ID and TTS done ledger."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.rotate_speech_sync(
            new_speech_id,
            assistant_initiated=assistant_initiated,
            reset_tts_done=reset_tts_done,
        )
    if has_shims:
        written = ["current_speech_id"]
        if assistant_initiated:
            written.append("_assistant_turn_speech_id")
        if reset_tts_done:
            written.extend(("_tts_done_queued_for_turn", "_tts_done_pending_until_ready"))
        _record_pre_state_fields(manager, *written)
    else:
        manager.current_speech_id = new_speech_id
        if assistant_initiated:
            manager._assistant_turn_speech_id = new_speech_id
        if reset_tts_done:
            manager._tts_done_queued_for_turn = False
            manager._tts_done_pending_until_ready = False
    return new_speech_id


def reset_manager_tts_done(manager: Any) -> None:
    """Synchronously clear both per-turn TTS completion flags on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.reset_tts_done_sync()
    if has_shims:
        _record_pre_state_fields(
            manager, "_tts_done_queued_for_turn", "_tts_done_pending_until_ready"
        )
    else:
        manager._tts_done_queued_for_turn = False
        manager._tts_done_pending_until_ready = False


def mark_manager_tts_done_queued(manager: Any) -> None:
    """Synchronously mark TTS completion sentinel as queued on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.mark_tts_done_queued_sync()
    if has_shims:
        _record_pre_state_fields(
            manager, "_tts_done_queued_for_turn", "_tts_done_pending_until_ready"
        )
    else:
        manager._tts_done_queued_for_turn = True
        manager._tts_done_pending_until_ready = False


def mark_manager_tts_done_pending(manager: Any) -> None:
    """Synchronously mark TTS completion sentinel as pending readiness on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.mark_tts_done_pending_sync()
    if has_shims:
        _record_pre_state_fields(manager, "_tts_done_pending_until_ready")
    else:
        manager._tts_done_pending_until_ready = True


def set_manager_tts_done_flags(
    manager: Any,
    *,
    queued: Optional[bool] = None,
    pending: Optional[bool] = None,
) -> None:
    """Synchronously set individual TTS completion flags on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.set_tts_done_flags_sync(queued=queued, pending=pending)
    if has_shims:
        written = []
        if queued is not None:
            written.append("_tts_done_queued_for_turn")
        if pending is not None:
            written.append("_tts_done_pending_until_ready")
        if written:
            _record_pre_state_fields(manager, *written)
    else:
        if queued is not None:
            manager._tts_done_queued_for_turn = bool(queued)
        if pending is not None:
            manager._tts_done_pending_until_ready = bool(pending)


def set_manager_assistant_turn_speech_id(
    manager: Any,
    speech_id: Optional[str],
) -> None:
    """Synchronously update ``assistant_turn_speech_id`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.turn.assistant_turn_speech_id = speech_id
    if has_shims:
        _record_pre_state_fields(manager, "_assistant_turn_speech_id")
    else:
        manager._assistant_turn_speech_id = speech_id


def set_manager_voice_turn_wrap_up_hold(
    manager: Any,
    turn_id: Optional[str],
) -> None:
    """Synchronously set or clear ``voice_turn_wrap_up_hold`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.set_voice_turn_wrap_up_hold_sync(turn_id)
    if has_shims:
        _record_pre_state_fields(manager, "_voice_turn_wrap_up_hold")
    else:
        manager._voice_turn_wrap_up_hold = turn_id


def set_manager_session_active(manager: Any, active: bool) -> None:
    """Synchronously set ``is_active`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.set_session_active_sync(active)
    if has_shims:
        _record_pre_state_fields(manager, "is_active")
    else:
        manager.is_active = bool(active)


def set_manager_session_ready(manager: Any, ready: bool) -> None:
    """Synchronously set ``session_ready`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.set_session_ready_sync(ready)
    if has_shims:
        _record_pre_state_fields(manager, "session_ready")
    else:
        manager.session_ready = bool(ready)


def set_manager_hot_swap_imminent(manager: Any, imminent: bool) -> None:
    """Synchronously set ``is_hot_swap_imminent`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.set_hot_swap_imminent_sync(imminent)
    if has_shims:
        _record_pre_state_fields(manager, "is_hot_swap_imminent")
    else:
        manager.is_hot_swap_imminent = bool(imminent)


def begin_manager_session_start(
    manager: Any,
    input_mode: Optional[str],
    *,
    count: Optional[int] = None,
) -> None:
    """Synchronously begin or increment a session start window on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.begin_session_start_sync(input_mode, count=count)
    if has_shims:
        _record_pre_state_fields(
            manager, "_starting_session_count", "_starting_input_mode"
        )
    else:
        next_count = (
            int(count)
            if count is not None
            else getattr(manager, "_starting_session_count", 0) + 1
        )
        manager._starting_session_count = next_count
        manager._starting_input_mode = input_mode


def end_manager_session_start(
    manager: Any,
    *,
    reset_count: bool = False,
) -> None:
    """Synchronously decrement or reset the session start window on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        sm.end_session_start_sync(reset_count=reset_count)
    if has_shims:
        _record_pre_state_fields(
            manager, "_starting_session_count", "_starting_input_mode"
        )
    else:
        next_count = (
            0
            if reset_count
            else max(0, getattr(manager, "_starting_session_count", 0) - 1)
        )
        manager._starting_session_count = next_count
        if next_count == 0:
            manager._starting_input_mode = None


def bump_manager_user_session_abandon_epoch(manager: Any) -> int:
    """Synchronously increment ``_user_session_abandon_epoch`` on ``manager``."""
    sm, has_shims = _resolve_manager_stage2_sm(manager)
    if sm is not None:
        new_epoch = sm.bump_user_session_abandon_epoch_sync()
        if has_shims:
            _record_pre_state_fields(manager, "_user_session_abandon_epoch")
        else:
            manager._user_session_abandon_epoch = new_epoch
        return new_epoch
    new_epoch = getattr(manager, "_user_session_abandon_epoch", 0) + 1
    manager._user_session_abandon_epoch = new_epoch
    return new_epoch


__all__ = [
    "CognitionMode",
    "ConnectionLifecycleState",
    "FocusThresholds",
    "ProactivePhase",
    "SessionEvent",
    "SessionStateMachine",
    "TurnOwner",
    "TurnPlaybackState",
    "_GenerationSignal",
    "_LoopSafeLatch",
    "begin_manager_session_start",
    "bump_manager_user_session_abandon_epoch",
    "conversation_busy",
    "end_manager_session_start",
    "mark_manager_tts_done_pending",
    "mark_manager_tts_done_queued",
    "reset_manager_tts_done",
    "rotate_manager_speech_id",
    "set_manager_assistant_turn_speech_id",
    "set_manager_hot_swap_imminent",
    "set_manager_session_active",
    "set_manager_session_ready",
    "set_manager_tts_done_flags",
    "set_manager_voice_turn_wrap_up_hold",
]
