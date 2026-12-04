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

"""Per-character user-activity tracker.

Combines the process-wide ``SystemSignalCollector`` with session-scoped
hooks (user/AI message timestamps, voice mode + RMS) and asks the
``ActivityStateMachine`` to emit a snapshot.

One ``UserActivityTracker`` exists per ``LLMSessionManager`` (so per
character). The collector singleton is shared. Tracker instances are
cheap — ~a few KB of buffers — so spinning one up for every active
character is fine.

Hook contract
-------------

Callers (mostly ``main_logic/core.py``) invoke these short, synchronous
methods at the points where signals occur:

  * ``on_user_message()``  — when the user submits text or finalises voice
  * ``on_ai_message()``    — when the AI's reply turn ends
  * ``on_voice_mode(active=True/False)``  — when entering / leaving voice
  * ``on_voice_rms()``     — when RMS / VAD detects user is speaking
  * ``on_screenshot()``    — placeholder for v2 (vision-described frames)

System signals (window, idle, CPU) are pulled at snapshot time from the
collector — there's no separate update path for those.

Snapshot consumer
-----------------

Only the proactive-chat code path calls ``get_snapshot()``. It runs on
the order of seconds (not milliseconds), so the small per-call cost of
running the state-machine classifier is irrelevant.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace as dc_replace

from main_logic.activity.snapshot import (
    ActivitySnapshot, ActivityState, AntiSlackPending, WorkBreakPending,
)
from main_logic.activity.state_machine import (
    ActivityStateMachine, observation_from_system,
)
from main_logic.activity.system_signals import (
    SystemSignalCollector, SystemSnapshot, get_system_signal_collector,
)
from utils.activity_config import get_activity_preferences
from utils.external_route_registry import is_external_route_active
from main_logic.activity.activity_guess_gate import ActivityGuessGate
from config import (
    ACTIVITY_GUESS_BACKOFF_BASE_SECONDS,
    ACTIVITY_GUESS_BACKOFF_MULTIPLIER,
    ACTIVITY_GUESS_BACKOFF_CAP_SECONDS,
    ACTIVITY_GUESS_SIG_CACHE_SIZE,
    GAME_CONTEXT_OWN_APP_GRACE_SECONDS,
)
from config.activity_keywords import (
    classify_browser_title,
    classify_process_name,
    classify_window_title,
    classify_window_title_with_alias,
    is_browser_process,
)

logger = logging.getLogger(__name__)


# Conversation buffers: small enough to keep prompt sizes tight, large
# enough to give the emotion-tier LLM real recent context.
_CONV_BUFFER_MAXLEN = 12

# How often the activity_guess background loop wakes up. The user
# specifically asked for 20s polling. The loop itself short-circuits
# when the state signature hasn't changed, so the LLM cost only adds
# up when activity is actually shifting.
_ACTIVITY_GUESS_TICK_SECONDS = 20.0

# The per-call minimum-interval floor + adaptive re-narrate backoff now live in
# ActivityGuessGate (configured via ACTIVITY_GUESS_BACKOFF_* in config); see
# main_logic/activity/activity_guess_gate.py. The old flat 30s floor is gone.

# How many recent foreground windows (with dwell) to feed the activity_guess LLM
# so its narration can describe the user's activity FLOW ("coded, then browsed,
# now chatting"), not just the instantaneous window. Canonical app names only —
# never window titles — see ActivityStateMachine.recent_window_trail.
_ACTIVITY_GUESS_WINDOW_TRAIL_LIMIT = 3
_ACTIVITY_GUESS_WINDOW_TRAIL_MAX_AGE_SECONDS = 600.0

# Frontend-pushed external signals are considered fresh for this many
# seconds. After that the tracker falls back to the local collector
# (which on remote deployments will be in degraded mode) — better to
# advertise "no signal" than to keep using stale window data.
#
# 15s = 3× the 5s heartbeat. The push pipeline stacks two unsynchronised
# 5s timers — the NEKO-PC bridge sampler (reads OS signals) and the
# renderer heartbeat (reads the bridge's cached snapshot + POSTs) — so
# worst-case data age can already approach ~10-12s before any loss. 15s
# therefore tolerates ~2 consecutive dropped pushes before falling back.
# Shorter (e.g. 10s) would thrash between fresh/degraded on a single
# drop over a lossy remote link; 30s keeps trusting a stale "user
# active" snapshot for too long after the heartbeat dies. 15s balances
# faster stale-detection against fallback thrash.
_EXTERNAL_SIGNAL_TTL_SECONDS = 15.0

# Minimum interval between accepted external-signal pushes for a given
# lanlan_name. Tuned together with the frontend heartbeat: the Electron
# preload pushes every ~5s, so anything more frequent is either a buggy
# client (re-entering the heartbeat) or spam. Enforced by the
# ``/api/activity_signal`` endpoint, not the tracker itself — the
# tracker is happily idempotent and just overwrites the last push.
#
# Pairs with TTL above: TTL is the "data freshness" window, this is the
# "request frequency" cap. TTL is 3× this interval, so the tracker
# tolerates ~2 consecutive rate-limited/dropped pushes and still has
# data within the freshness window.
_EXTERNAL_SIGNAL_MIN_INTERVAL = 5.0


# ── Break-reminder defaults ─────────────────────────────────────────
# Override per-character via ``user_preferences.json::__global_conversation__::activity::thresholds``.
# All values are minutes / seconds; the probability has its own dedicated
# field on ``ActivityPreferences`` because 0 is meaningful (disabled) and
# the threshold parser rejects ≤0.

# Cumulative focused_work minutes that arms the water-break reminder.
# Once armed, the next proactive_chat round in focused_work fires the
# minimal-Phase-2 nudge and resets the accumulator.
_WORK_BREAK_MINUTES = 30

# How long a queued ``WorkBreakPending`` stays valid if proactive_chat
# never fires. After this window the pending is dropped (the user has
# clearly stopped focusing or the moment passed); the accumulator stays
# at its current value so the next focused_work stretch can re-arm.
_WORK_BREAK_PENDING_WINDOW_SECONDS = 5 * 60

# Minimum focused_work session length before exiting it can fire an
# anti-slack reminder. Below this, the user probably opened the wrong
# window by accident — don't lecture them.
_ANTI_SLACK_MIN_FOCUS_MINUTES = 5

# Per-character cooldown after a successful anti-slack delivery. Decoupled
# from the water-break / mini-game cooldowns so the two reminder types
# don't accidentally throttle each other.
_ANTI_SLACK_COOLDOWN_MINUTES = 15

# How long a queued ``AntiSlackPending`` stays valid. The transition is
# the trigger; if proactive doesn't fire within this window the moment
# is gone (user has already settled into the new activity for a while).
_ANTI_SLACK_PENDING_WINDOW_SECONDS = 5 * 60

# Probability that a fired water-break reminder pivots into a "rest +
# mini-game invite" branch instead of the regular drink/stretch nudge.
# Falls through to ActivityPreferences override (0 disables).
_WORK_BREAK_GAME_INVITE_PROBABILITY = 0.5

# Cap on per-tick accumulator advance. Filters clock jumps / process
# suspends / first-call jitter so a long gap between ticks doesn't
# silently credit minutes the user didn't actually spend focused.
_BREAK_REMINDER_TICK_MAX_DELTA_SECONDS = 30.0

# States that count as "leisure" for anti-slack transition detection.
# Idle is intentionally excluded — sitting at the desk staring is often
# thinking, not slacking — as are voice_engaged / chatting (they are
# producing). transitioning is excluded because it's not an end state.
_ANTI_SLACK_LEISURE_STATES: frozenset[str] = frozenset({
    'casual_browsing', 'focused_video', 'gaming',
})


def _privacy_mode_active() -> bool:
    """Whether the user has enabled privacy mode. The whole tracker should short-circuit when on.

    Stored as the inverse of the frontend ``proactiveVisionEnabled`` (see utils.preferences).
    The exception path is fail-closed: any read error is treated as "privacy mode on" —
    better to lose the tracker briefly than to let "can't read the setting" be equivalent
    to "user didn't enable privacy". The normal "user didn't enable privacy" path goes
    through ``is_privacy_mode_enabled`` returning False and never enters the except branch.
    """
    try:
        from utils.preferences import is_privacy_mode_enabled
        return is_privacy_mode_enabled()
    except Exception as e:
        logger.warning(
            'privacy mode check failed, defaulting to enabled (fail-closed): %s', e,
        )
        return True


def _catalog_game_capture_allowed() -> bool:
    """Whether explicit persisted settings permit stamping static-catalog games.

    Unlike ``_privacy_mode_active()`` (which treats an absent
    ``proactiveVisionEnabled`` key as vision-on), game context stamps persist
    into conversation history and fact-extraction prompts. Mirror
    ``lifecycle._maybe_kick_activity_loop_for_context_prompt``: require an
    explicit ``proactiveVisionEnabled is True`` in persisted settings; missing
    keys, ``False``, non-bool values, or read errors all fail closed (False).
    """
    try:
        from utils.preferences import load_global_conversation_settings
        settings = load_global_conversation_settings(strict=True)
        return (
            isinstance(settings, dict)
            and settings.get('proactiveVisionEnabled') is True
        )
    except Exception as e:
        logger.warning(
            'catalog game capture permission check failed, disabling (fail-closed): %s',
            e,
        )
        return False


def _classify_static_catalog_game(
    sys_snap: SystemSnapshot,
) -> tuple[str, tuple[str, str] | None, str]:
    """Classify a system snapshot strictly against static catalog game rules.

    Bypasses ``ActivityPreferences`` user overrides, rejects browser windows
    (except browser-hosted N.E.K.O web UI tabs matching ``own_app``, mirroring
    ``state_machine.observation_from_system``) and non-game processes (work,
    communication, entertainment, launcher, private) before consulting
    window-title game hits, and refuses bare ``.exe`` fallback. Returns
    ``(kind, (canonical, alias) | None, reason_code)``.
    """
    has_title = bool(sys_snap.window_title and sys_snap.window_title.strip())
    has_proc = bool(sys_snap.process_name and sys_snap.process_name.strip())
    if not sys_snap.os_signals_available or (not has_title and not has_proc):
        return 'none', None, 'no_signal'

    if is_browser_process(sys_snap.process_name):
        if (
            classify_browser_title(sys_snap.window_title).category == 'unknown'
            and classify_window_title(sys_snap.window_title).category == 'own_app'
        ):
            return 'own_app', None, 'own_app'
        return 'other', None, 'browser'

    proc_res = classify_process_name(sys_snap.process_name)
    if proc_res.category == 'private':
        return 'other', None, 'private'
    if proc_res.category == 'own_app':
        return 'own_app', None, 'own_app'
    if (
        proc_res.category in ('work', 'communication', 'entertainment')
        or (proc_res.category == 'gaming' and proc_res.subcategory == 'launcher')
    ):
        return 'other', None, 'process_cross_check_rejected'

    title_res, matched_alias = classify_window_title_with_alias(sys_snap.window_title)
    if title_res.category == 'private':
        return 'other', None, 'private'
    if title_res.category == 'own_app':
        return 'own_app', None, 'own_app'
    if (
        title_res.category == 'gaming'
        and title_res.subcategory == 'game'
        and title_res.canonical
        and matched_alias
    ):
        return 'game', (title_res.canonical, matched_alias), 'title_hit'

    if proc_res.category == 'gaming' and proc_res.subcategory == 'game':
        return 'other', None, 'process_only'
    return 'other', None, 'unknown'


def _proactive_chat_enabled() -> bool:
    """Whether the proactive-chat master switch is on.

    The emotion-tier LLM narration from ``activity_guess`` only feeds the state_section of
    proactive Phase 2 — there is no other consumer, so computing it while proactive chat is
    off is pure waste. The loop uses this to skip the LLM part, so when "the experiment
    group kicks the loop for context prompts but the user hasn't enabled proactive chat",
    only the cheap rule polling + context prompt detection remain, with zero LLM cost.

    Fail-open: a missing key *or* a read error both return True. Misjudging "off" would
    swallow the activity narration a proactive-on user should get (hurts a user-visible
    feature), while misjudging "on" merely computes one extra narration (small cost), so
    we prefer "compute too much". Users who explicitly turned proactive chat off have
    key=false (the frontend always syncs this key) and still take the skip branch, so the
    cost fix keeps working for the mainstream case; only brand-new sessions that never
    synced settings fall into the narrow missing→True path, which is negligible.
    """
    try:
        from utils.preferences import load_global_conversation_settings
        return bool(load_global_conversation_settings().get('proactiveChatEnabled', True))
    except Exception as e:
        logger.debug('proactive_chat_enabled check failed, defaulting to True: %s', e)
        return True


class UserActivityTracker:
    """Per-character activity inference engine.

    Lifecycle: created when ``LLMSessionManager`` is constructed; lives
    as long as that manager does. The shared system collector is
    started lazily on first ``get_snapshot()`` call so unit tests that
    only construct a tracker don't spin up a poller.
    """

    def __init__(
        self,
        lanlan_name: str,
        *,
        collector: SystemSignalCollector | None = None,
    ) -> None:
        """
        Parameters
        ----------
        lanlan_name:
            Character handle this tracker is bound to. Used for log
            attribution; the tracker itself doesn't reach into character
            state.
        collector:
            Optional collector injection — defaults to the process
            singleton. Kept overridable so tests can pass a fake.
        """
        self.lanlan_name = lanlan_name
        self._sm = ActivityStateMachine()
        self._collector = collector or get_system_signal_collector()
        self._collector_started = False

        # Conversation buffers for emotion-tier LLM enrichment input.
        # Tuples of (timestamp, text). User-side captures whatever the
        # voice transcript / text message handler passes through;
        # AI-side mirrors the per-turn buffer at turn-end time.
        self._user_msg_buffer: deque[tuple[float, str]] = deque(maxlen=_CONV_BUFFER_MAXLEN)
        self._ai_msg_buffer: deque[tuple[float, str]] = deque(maxlen=_CONV_BUFFER_MAXLEN)

        # open_threads cache. ``_conv_seq`` increments on EITHER side of
        # the conversation moving (``on_user_message`` OR ``on_ai_message``)
        # — open threads can be opened by AI promises and abandoned
        # mid-sentences from either party, not just user replies.
        # ``_open_threads_computed_at_seq`` records the seq at the
        # moment of the last successful compute. When seqs match, the
        # cache is fresh; mismatch → kickoff is allowed to spawn a new
        # compute.
        self._conv_seq: int = 0
        self._open_threads_cache: list[str] = []
        self._open_threads_computed_at_seq: int = -1
        self._open_threads_task: asyncio.Task | None = None

        # adaptive-backoff gate + per-signature narration cache. The gate
        # decides when the heartbeat may pay for an emotion-tier narration call
        # (coarse (state, window-category) signature, per-signature exponential
        # backoff, novelty bypass — see ActivityGuessGate) AND stores the last
        # narration per signature, so get_snapshot always serves the narration
        # for the activity the user is in right now. Replaces the old flat 30s
        # floor + exact-app signature + single global narration cache, which let
        # window flicker burn one (silent) call every ~40s.
        self._activity_guess_gate = ActivityGuessGate(
            base_seconds=ACTIVITY_GUESS_BACKOFF_BASE_SECONDS,
            cap_seconds=ACTIVITY_GUESS_BACKOFF_CAP_SECONDS,
            cache_size=ACTIVITY_GUESS_SIG_CACHE_SIZE,
            backoff_multiplier=ACTIVITY_GUESS_BACKOFF_MULTIPLIER,
        )
        self._activity_guess_loop_task: asyncio.Task | None = None
        self._topic_candidate_task: asyncio.Task | None = None

        # Frontend-pushed system signal (for remote deployments where the
        # backend's local OS APIs see only the server, not the user).
        # When fresh (<= _EXTERNAL_SIGNAL_TTL_SECONDS), this overrides
        # the local collector entirely. Stale → fall back to collector
        # (which on a remote backend reports os_signals_available=False
        # and the state machine's snapshot makes that explicit).
        self._external_system_snap: SystemSnapshot | None = None
        # Pure read-only static catalog game cache for line stamping:
        # ``(canonical, matched_alias, wall_clock_ts)`` refreshed on heartbeat ticks,
        # external pushes, and line-stamp peeks without advancing ``_sm``.
        self._last_catalog_game: tuple[str, str, float] | None = None

        # ── Break-reminder accumulator + transition tracking ────────
        # Single timestamp drives both: each tick computes
        # ``now - _break_tick_last_at`` and credits the delta (capped) to
        # the appropriate timer based on the current state. 0.0 = "first
        # tick, no delta to credit yet".
        self._break_tick_last_at: float = 0.0

        # Cumulative focused_work seconds. Accumulates while state ==
        # focused_work, OR state == transitioning AND accumulator > 0
        # (transitioning extends an in-progress focus session — quick
        # window flicks don't break the timer). Any other state resets
        # to 0 immediately. See ``_tick_break_reminders``.
        self._work_acc_seconds: float = 0.0

        # State + session bookkeeping. ``_last_known_state`` lets us
        # detect transitions across ticks; ``_focused_work_session_*``
        # let us report how long the just-ended focused_work session
        # was when an anti-slack transition fires.
        self._last_known_state: ActivityState | None = None
        self._focused_work_session_started_at: float | None = None
        self._focused_work_session_app: str | None = None

        # Anti-slack cooldown: epoch time of the last successful
        # delivery. Until ``now - this >= cooldown_seconds`` no new
        # AntiSlackPending is emitted (the cooldown gate runs at
        # transition-detection time, not at delivery — symmetrical with
        # the mini-game invite cooldown shape).
        self._anti_slack_last_fired_at: float = 0.0

        # Pending payloads. Lifecycle:
        #   * Set when conditions trigger (water: focused_work +
        #     accumulator past threshold; anti-slack: focused_work →
        #     leisure transition past min focus + cooldown OK).
        #   * Cleared by ``mark_work_break_used`` /
        #     ``mark_anti_slack_used`` after successful delivery.
        #   * Auto-cleared at tick time when the validity window
        #     (``_WORK_BREAK_PENDING_WINDOW_SECONDS`` / ``_ANTI_SLACK_*``)
        #     expires or the state changes to one that invalidates the
        #     pending (e.g. anti-slack pending dies if user returns
        #     to focused_work).
        # Stored as dicts (not frozen dataclasses) so we can stamp a
        # ``set_at`` timestamp for window-expiry checks; the snapshot
        # builds the frozen WorkBreakPending / AntiSlackPending from
        # these.
        self._work_break_pending: dict | None = None
        self._anti_slack_pending: dict | None = None

        # ── Context dialogs (frontend A/B treatment group) ──────────────────────────
        # On entering games/entertainment or focused work, send a one-shot frontend signal prompting
        # whether to enable/disable screen-sharing sources (treatment only, once per type/session). Backend detects
        # entry and pushes; frontend handles group assignment and deduplication.
        #   * ``_context_prompt_pending``: one-shot slot set by ``_tick_break_reminders``
        #     on entering target states (synchronously safe dict assignment), drained by async
        #     ``_activity_guess_loop`` heartbeats before awaiting push callbacks. Later writes overwrite earlier ones
        #     (only latest transition between drains is needed).
        #   * ``_on_context_prompt``: async core.py callback, signature ``(context: str)``;
        #     context is 'play' (games/entertainment) or 'work' (focused work). No injection means no push.
        self._context_prompt_pending: dict | None = None
        self._on_context_prompt: Callable[[str], Awaitable[None]] | None = None
        # Predicate for whether activity_guess narration has a downstream consumer. The injector
        # (core.py) provides a bool callback: True means nobody consumes current narration
        # (session is goodbye_silent; proactive Phase 2 bails at entry), so skip this tick's
        # expensive emotion-tier LLM call. Rule heartbeats (break reminders / context dialogs)
        # still tick normally. Without injection, never suppress (preserve old behavior).
        self._narration_suppressed_check: Callable[[], bool] | None = None
        # Context-dialog previous-state baseline, independent of break reminders' _last_known_state,
        # reset separately at each session start (reset_context_prompt_baseline), allowing
        # unchanged states across sessions to count as entry and prompt again (frontend deduplicates by app session),
        # without disturbing break/anti-slack state machines.
        self._context_prompt_last_state: ActivityState | None = None

    # ── hooks (called from core.py and friends) ─────────────────

    def on_user_message(self, *, text: str | None = None, now: float | None = None) -> None:
        """Stamp a "user said something" event.

        Drives the focused_work `recent_input` heuristic, the
        ``seconds_since_user_msg`` field, and (when ``text`` is given)
        the conversation buffer the emotion-tier LLM enrichment reads
        from. Also bumps ``_conv_seq`` so the next
        ``kickoff_open_threads_compute`` call knows the cache is stale.
        """
        ts = now if now is not None else time.time()
        self._sm.update_user_message(now=ts)
        self._conv_seq += 1
        # Privacy mode: omit user-message text from buffers, preventing enrichment LLM exposure
        # of old data when privacy is disabled again. Still update state-machine timestamps
        # for downstream idle / focused_work decisions; discard only text.
        if text and not _privacy_mode_active():
            cleaned = text.strip()[:1000]
            self._user_msg_buffer.append((ts, cleaned))

    def on_ai_message(self, *, text: str | None = None, now: float | None = None) -> None:
        """Stamp an "AI just spoke" event.

        ``text`` is optional. When provided, the state machine runs the
        question heuristic over it: if the AI's reply trips the heuristic
        (ends with ``?`` / ``？`` / a CN sentence-final question particle),
        an unfinished-thread record opens — Phase 2 will be allowed up to
        ``UNFINISHED_THREAD_MAX_FOLLOWUPS`` (default 1) follow-up within
        the 5-minute window even in restricted_screen_only states.

        Text is also appended to the AI conversation buffer so the
        emotion-tier LLM enrichment has recent context to reason over.
        """
        ts = now if now is not None else time.time()
        self._sm.update_ai_message(text=text, now=ts)
        if text and not _privacy_mode_active():
            cleaned = text.strip()[:1000]
            self._ai_msg_buffer.append((ts, cleaned))
            # AI also opens threads (promises, abandoned mid-sentences) →
            # bump _conv_seq so kickoff_open_threads_compute will recompute.
            # Empty / no-text turns (errors / silenced) skip the bump,
            # since nothing in the buffer changed.
            self._conv_seq += 1

    def is_private_activity_active(self) -> bool:
        """Whether the latest activity state is private/redacted."""
        try:
            return self._sm._current_state == 'private'
        except Exception:
            return True

    def mark_unfinished_thread_used(self) -> None:
        """Record that a proactive emission just used the override slot.

        Called by ``main_routers/system_router.py`` after a successful
        proactive turn whenever the snapshot's ``unfinished_thread`` was
        active going in. Increments the per-thread follow-up counter;
        once the cap is hit, the state machine drops the thread record
        and the override is no longer offered to the prompt.
        """
        self._sm.mark_unfinished_thread_used()

    def on_voice_mode(self, active: bool) -> None:
        """Toggle voice-mode flag.

        Called when ``LLMSessionManager`` starts/stops a voice session.
        Without this, ``voice_engaged`` cannot fire — the state machine
        treats voice mode as a hard prerequisite.
        """
        self._sm.update_voice_mode(active)

    def on_voice_rms(self, *, now: float | None = None) -> None:
        """Mark user voice activity (RMS / VAD over threshold).

        Called whenever the audio capture path detects the user is
        speaking. Tracker only stores the most recent timestamp;
        ``VOICE_ACTIVE_WINDOW_SECONDS`` decides what counts as "current".
        """
        self._sm.update_voice_rms(now=now)

    def on_screenshot(self, *, now: float | None = None) -> None:
        """Hook for vision-described screenshots.

        v1: no-op. v2 will feed a brief description into a side buffer
        so the state-machine reasons can quote what's on screen. Left
        as a method so the integration sites in core.py can be wired
        now and start emitting events.
        """
        # Intentionally empty — v1 keeps this rules-only.
        return None

    def push_external_system_signal(
        self,
        *,
        window_title: str | None = None,
        process_name: str | None = None,
        idle_seconds: float | None = None,
        cpu_avg_30s: float | None = None,
        gpu_utilization: float | None = None,
        now: float | None = None,
    ) -> None:
        """Inject OS signals from outside the backend (frontend push).

        For remote-deployment scenarios where the Python backend isn't
        running on the user's machine: ``GetForegroundWindow`` and
        friends would report the *server's* state, useless for tracking
        the user. The expected pattern is:

          1. The frontend (Electron / browser / mobile shell) reads its
             local-OS signals — active window title + owning process,
             system idle seconds, GPU utilisation.
          2. It POSTs them to the backend on a heartbeat (~5-10s).
          3. The endpoint calls this method.

        Each push refreshes the timestamp; staleness past
        ``_EXTERNAL_SIGNAL_TTL_SECONDS`` causes the tracker to fall
        back to the local collector (which on remote backends will
        report ``os_signals_available=False`` so the prompt can adapt).

        All fields are optional — pass whatever the frontend can read.
        Missing fields fall through to neutral defaults; ``window_title``
        and ``process_name`` being None alongside a known ``idle_seconds``
        means "no foreground window right now" (legitimate — e.g., desktop
        visible), whereas a push with neither window info nor ``idle_seconds``
        marks ``os_signals_available=False``.
        """
        ts = now if now is not None else time.time()
        has_window = bool(
            (window_title is not None and window_title.strip() != "")
            or (process_name is not None and process_name.strip() != "")
        )
        snap = SystemSnapshot(
            timestamp=ts,
            idle_seconds=idle_seconds,
            cpu_avg_30s=cpu_avg_30s if cpu_avg_30s is not None else 0.0,
            cpu_instant=cpu_avg_30s if cpu_avg_30s is not None else 0.0,
            window_title=window_title,
            process_name=process_name,
            gpu_utilization=gpu_utilization,
            os_signals_available=has_window or (idle_seconds is not None),
        )
        self._external_system_snap = snap
        if not _catalog_game_capture_allowed():
            self._last_catalog_game = None
        else:
            self._update_catalog_game_cache(snap, now=ts)

    def _update_catalog_game_cache(
        self, sys_snap: SystemSnapshot, *, now: float,
    ) -> tuple[dict[str, str] | None, str]:
        """Refresh the lightweight wall-clock game cache without advancing ``_sm``."""
        kind, pair, reason = _classify_static_catalog_game(sys_snap)
        if kind == 'game' and pair is not None:
            canonical, alias = pair
            sample_ts = sys_snap.timestamp if sys_snap.timestamp > 0.0 else now
            if sample_ts > now:
                sample_ts = now
            self._last_catalog_game = (canonical, alias, sample_ts)
            return {'canonical': canonical, 'alias': alias}, reason
        if kind == 'own_app':
            cached = self._last_catalog_game
            if cached is None:
                return None, 'own_app_empty'
            canonical, alias, seen_at = cached
            if 0.0 <= now - seen_at <= GAME_CONTEXT_OWN_APP_GRACE_SECONDS:
                return {'canonical': canonical, 'alias': alias}, 'own_app_grace'
            self._last_catalog_game = None
            return None, 'own_app_expired'
        self._last_catalog_game = None
        return None, reason

    def peek_active_catalog_game_with_reason(
        self, *, now: float | None = None,
    ) -> tuple[dict[str, str] | None, str]:
        """Read the current verified static-catalog game without advancing state.

        Fail-closed unless ``proactiveVisionEnabled`` is explicitly ``True``.
        Used on the Main speech path and replay evaluation; never calls
        ``get_snapshot()``.
        """
        if not _catalog_game_capture_allowed():
            self._last_catalog_game = None
            return None, 'privacy_mode'
        return self._peek_catalog_game_after_privacy(now=now)

    def _peek_catalog_game_after_privacy(
        self, *, now: float | None = None,
    ) -> tuple[dict[str, str] | None, str]:
        """Compute active catalog game after the caller verified explicit capture permission."""
        ts = now if now is not None else time.time()
        sys_snap = self._select_system_snapshot(ts)
        return self._update_catalog_game_cache(sys_snap, now=ts)

    def peek_active_catalog_game(
        self, *, now: float | None = None,
    ) -> dict[str, str] | None:
        """Return ``{"canonical": ..., "alias": ...}`` when active, else ``None``."""
        return self.peek_active_catalog_game_with_reason(now=now)[0]

    async def apeek_active_catalog_game(
        self, *, now: float | None = None,
    ) -> dict[str, str] | None:
        """Async variant offloading the fail-closed opt-in check off the event loop."""
        if not await asyncio.to_thread(_catalog_game_capture_allowed):
            self._last_catalog_game = None
            return None
        return self._peek_catalog_game_after_privacy(now=now)[0]

    # ── snapshot ────────────────────────────────────────────────

    async def get_snapshot(self, *, now: float | None = None) -> ActivitySnapshot:
        """Pull system signals and emit a fresh snapshot.

        Async because it ensures the system collector has been started
        (a one-shot ``await`` on first call). Subsequent calls are
        effectively synchronous. The returned snapshot has cached
        emotion-tier enrichment fields (``activity_scores``,
        ``activity_guess``, ``open_threads``) merged in — except when
        the resolved state is ``private``, in which case enrichment
        is suppressed (LLM input + cached output both bypassed) so the
        user's secret context never reaches the model.
        """
        await self._ensure_collector_started()
        self._refresh_prefs()
        game_capture_allowed = await asyncio.to_thread(_catalog_game_capture_allowed)

        ts = now if now is not None else time.time()

        sys_snap = self._select_system_snapshot(ts)
        if not game_capture_allowed:
            self._last_catalog_game = None
        else:
            self._update_catalog_game_cache(sys_snap, now=ts)
        self._sm.update_system(sys_snap)
        self._sm.update_window(
            observation_from_system(sys_snap, self._sm._prefs),
            now=ts,
        )

        snap = self._sm.get_snapshot(now=ts)
        # Tick break-reminder accumulator + transition detection BEFORE
        # building pending fields. Done after sm.get_snapshot so we have
        # the resolved state (focused_work / leisure / etc) to drive
        # accumulator and transition logic.
        self._tick_break_reminders(snap, now=ts)
        if snap.state == 'private':
            # Privacy lockdown — explicitly empty enrichment fields rather
            # than splicing in caches built from earlier (non-private)
            # state. Even though state machine drops the title/process
            # at update_window, the cached enrichment narrative might
            # still reference what the user was doing 30s ago, which
            # could leak intent ("master is logging into bank...").
            # Pending break-reminder fields also dropped — no proactive
            # interrupt while a sensitive app is foreground.
            return dc_replace(
                snap,
                activity_scores={},
                activity_guess='',
                open_threads=[],
                work_break_pending=None,
                anti_slack_pending=None,
            )
        # Patch in emotion-tier enrichment caches. ``snap`` is a frozen
        # dataclass; ``replace`` returns a new instance without mutating
        # the original. Callers always get a self-consistent snapshot.
        # Serve the narration for the activity the user is in RIGHT NOW, not
        # whichever signature fired last: with the per-signature backoff a
        # re-narration can be suppressed, so a single global slot could hand the
        # proactive prompt a narration for a different activity. cached() returns
        # ('', {}) for a not-yet-narrated signature — honest, not stale-wrong.
        cur_scores, cur_guess = self._activity_guess_gate.cached(
            self._coarse_activity_sig(snap)
        )
        return dc_replace(
            snap,
            activity_scores=dict(cur_scores),
            activity_guess=cur_guess,
            open_threads=list(self._open_threads_cache),
            work_break_pending=self._build_work_break_pending(),
            anti_slack_pending=self._build_anti_slack_pending(),
        )

    def get_snapshot_sync(self, *, now: float | None = None) -> ActivitySnapshot:
        """Synchronous variant for callers outside an event loop.

        Useful for unit tests and any sync-context debug logging. Skips
        the collector-start guard — callers must ensure collection is
        running, or accept that ``SystemSnapshot`` defaults will be in
        play. Enrichment caches are merged in the same way as
        ``get_snapshot``, with the same private-state suppression.
        """
        self._refresh_prefs()
        ts = now if now is not None else time.time()
        # Use _select_system_snapshot to honour frontend-pushed signals
        # exactly like the async path — otherwise remote deployments
        # would silently fall back to the local (server-side) collector
        # in sync callers.
        sys_snap = self._select_system_snapshot(ts)
        if not _catalog_game_capture_allowed():
            self._last_catalog_game = None
        else:
            self._update_catalog_game_cache(sys_snap, now=ts)
        self._sm.update_system(sys_snap)
        self._sm.update_window(
            observation_from_system(sys_snap, self._sm._prefs),
            now=ts,
        )
        snap = self._sm.get_snapshot(now=ts)
        self._tick_break_reminders(snap, now=ts)
        if snap.state == 'private':
            return dc_replace(
                snap,
                activity_scores={},
                activity_guess='',
                open_threads=[],
                work_break_pending=None,
                anti_slack_pending=None,
            )
        # Serve the narration for the activity the user is in RIGHT NOW, not
        # whichever signature fired last: with the per-signature backoff a
        # re-narration can be suppressed, so a single global slot could hand the
        # proactive prompt a narration for a different activity. cached() returns
        # ('', {}) for a not-yet-narrated signature — honest, not stale-wrong.
        cur_scores, cur_guess = self._activity_guess_gate.cached(
            self._coarse_activity_sig(snap)
        )
        return dc_replace(
            snap,
            activity_scores=dict(cur_scores),
            activity_guess=cur_guess,
            open_threads=list(self._open_threads_cache),
            work_break_pending=self._build_work_break_pending(),
            anti_slack_pending=self._build_anti_slack_pending(),
        )

    # ── break-reminder accumulator + transition detection ──────────

    def _tick_break_reminders(self, snap: ActivitySnapshot, *, now: float) -> None:
        """Advance the focused_work accumulator and detect leisure transitions.

        Idempotent and tolerant of arbitrary call frequency: per-call
        delta is bounded by ``_BREAK_REMINDER_TICK_MAX_DELTA_SECONDS``,
        so a long gap between calls (process suspend, idle deployment,
        first-call bootstrap) doesn't silently credit minutes the user
        didn't actually spend focused.

        Called from ``get_snapshot``, ``get_snapshot_sync``, and the 20s
        ``_activity_guess_loop`` — the latter ensures state transitions
        are caught even when no proactive_chat round queries the tracker.

        Reads thresholds via ``self._sm._prefs.thresholds`` so user
        edits to ``user_preferences.json`` take effect on the next
        cache reload tick (mirrors how the state machine handles
        live-edit user overrides).
        """
        thresholds = self._sm._prefs.thresholds

        # Resolve thresholds with code-default fallbacks. Live-edit safe:
        # _refresh_prefs runs on every get_snapshot path; threshold
        # constants reload via the activity_config 30s cache.
        work_break_seconds = float(
            thresholds.get('work_break_minutes', _WORK_BREAK_MINUTES)
        ) * 60.0
        work_break_window = float(
            thresholds.get('work_break_pending_window_seconds', _WORK_BREAK_PENDING_WINDOW_SECONDS)
        )
        anti_slack_min_focus_seconds = float(
            thresholds.get('anti_slack_min_focus_minutes', _ANTI_SLACK_MIN_FOCUS_MINUTES)
        ) * 60.0
        anti_slack_cooldown_seconds = float(
            thresholds.get('anti_slack_cooldown_minutes', _ANTI_SLACK_COOLDOWN_MINUTES)
        ) * 60.0
        anti_slack_window = float(
            thresholds.get('anti_slack_pending_window_seconds', _ANTI_SLACK_PENDING_WINDOW_SECONDS)
        )

        state = snap.state

        # Capture accumulator BEFORE advance/reset. Used as the
        # authoritative session length when the anti-slack branch fires
        # below — wall-clock ``now - session_started_at`` would inflate
        # after a long process suspend / sleep / stall (the gap discard
        # in the advance block prevents the accumulator from ticking
        # through the dead window, but ``session_started_at`` still
        # points at pre-suspend time). Codex P1 review: PR #1226.
        session_acc_at_start = self._work_acc_seconds

        # ── Accumulator advance ─────────────────────────────────
        # First tick has no delta to credit — record now and exit. The
        # next call computes a real delta against this point.
        if self._break_tick_last_at == 0.0:
            self._break_tick_last_at = now
        else:
            raw_delta = now - self._break_tick_last_at
            self._break_tick_last_at = now
            # Ignore zero / negative (clock jump) and overlong (suspended
            # process / forgot-to-tick) gaps. Either bucket means the
            # accumulator can't safely advance: we don't actually know
            # what state the user was in during that gap.
            if 0 < raw_delta <= _BREAK_REMINDER_TICK_MAX_DELTA_SECONDS:
                if state == 'focused_work':
                    self._work_acc_seconds += raw_delta
                elif state == 'transitioning' and self._work_acc_seconds > 0:
                    # Transitioning during a real focus session = quick
                    # IDE↔terminal↔browser-docs flick. Don't break the
                    # streak. (When acc=0 we never started a session, so
                    # transitioning by itself can't kick one off.)
                    self._work_acc_seconds += raw_delta
                else:
                    # Any other state immediately resets — per user spec.
                    self._work_acc_seconds = 0.0
            else:
                # Unsafe delta — two buckets, same conservative cleanup:
                #   * ``raw_delta > cap`` — long gap (process suspend /
                #     sleep / forgot-to-tick). Don't know what state
                #     the user was in during the gap.
                #   * ``raw_delta <= 0`` — non-monotonic clock (NTP
                #     rollback, manual time change, duplicate ts). Can't
                #     credit; pre-rollback focus also can't be trusted
                #     to extend through the inverted segment.
                # In both cases, allowing the in-range branch above to
                # not run means the "any other state immediately resets"
                # rule never fires for non-focus ticks — pre-transition
                # focus minutes leak forward into post-gap focused_work
                # and trip water_break_pending earlier than 30 min of
                # genuine post-gap focus warrants. Codex P2 reviews:
                # PR #1226 (long-gap and non-positive-delta findings).
                #
                # Conservative reset of everything that could carry
                # stale pre-event context:
                #   * accumulator → 0
                #   * _last_known_state → None forces the bookkeeping
                #     below to treat any post-event focused_work as a
                #     fresh session entry, AND prevents anti-slack from
                #     firing on a focused_work → leisure transition
                #     observed across the unsafe-delta tick.
                #   * Pending dicts cleared since the snapshot they
                #     reference is now ancient.
                self._work_acc_seconds = 0.0
                self._last_known_state = None
                self._context_prompt_last_state = None
                self._work_break_pending = None
                self._anti_slack_pending = None

        # ── Focused_work session bookkeeping (for anti-slack transition) ─
        # Track entry/exit so we can report the just-ended session length
        # and app name when the user pivots to leisure.
        prev_known = self._last_known_state
        active_window = snap.active_window
        active_canonical = (
            active_window.canonical if active_window and active_window.canonical
            else (active_window.title if active_window and active_window.title else None)
        )
        if state == 'focused_work':
            if prev_known != 'focused_work':
                # Entering focused_work. Clear any anti-slack pending —
                # user is back at it, no need to nag.
                self._focused_work_session_started_at = now
                self._focused_work_session_app = active_canonical
                self._anti_slack_pending = None
            elif self._focused_work_session_app is None and active_canonical:
                # Late-arriving canonical (the state already became
                # focused_work but the active_window was None at entry).
                self._focused_work_session_app = active_canonical
        elif state == 'transitioning' and prev_known == 'focused_work':
            # Mid-flick to a sibling work window — keep session timer
            # running, don't reset (mirrors the accumulator rule).
            pass
        elif prev_known == 'focused_work' or (
            prev_known == 'transitioning' and self._focused_work_session_started_at is not None
        ):
            # Just left focused_work (possibly via transitioning). Capture
            # the session length and app, then evaluate anti-slack.
            session_started = self._focused_work_session_started_at
            session_app = self._focused_work_session_app
            self._focused_work_session_started_at = None
            self._focused_work_session_app = None
            if (
                session_started is not None
                and state in _ANTI_SLACK_LEISURE_STATES
            ):
                # Use the accumulator value captured at tick start
                # (before reset) — it honors the long-gap discard rule,
                # while ``now - session_started`` would credit the user
                # with sleep/suspend time as if they'd been working.
                session_seconds = session_acc_at_start
                cooldown_ok = (
                    self._anti_slack_last_fired_at == 0.0
                    or (now - self._anti_slack_last_fired_at) >= anti_slack_cooldown_seconds
                )
                if (
                    session_seconds >= anti_slack_min_focus_seconds
                    and cooldown_ok
                ):
                    new_canonical = active_canonical or ''
                    self._anti_slack_pending = {
                        'set_at': now,
                        'minutes': max(1, int(session_seconds / 60)),
                        'prev_app': session_app or '',
                        'new_app': new_canonical,
                    }

        # Anti-slack pending invalidation: state moved out of leisure
        # before we got to deliver — the moment is gone.
        if (
            self._anti_slack_pending is not None
            and state not in _ANTI_SLACK_LEISURE_STATES
        ):
            self._anti_slack_pending = None
        # Anti-slack pending window expiry.
        if (
            self._anti_slack_pending is not None
            and (now - self._anti_slack_pending['set_at']) > anti_slack_window
        ):
            self._anti_slack_pending = None

        # ── One-shot context-dialog detection (frontend A/B treatment group) ────────────────
        # Set pending only on entering a target state (state differs from previous); do not repeat while unchanged,
        # avoiding 20s heartbeat spam. Frontend handles assignment and per-session deduplication.
        #   gaming / casual_browsing (entertainment: gaming/anime/video) -> 'play'
        #   focused_work (entering focused work)                       -> 'work'
        # Use context-specific _context_prompt_last_state rather than _last_known_state, which persists
        # across sessions and misses entry when a user ends one session gaming and starts another still gaming.
        # reset_context_prompt_baseline clears the dedicated baseline to None at each session start,
        # so current state counts as fresh entry. None (first start / unsafe-delta reset /
        # new session) always means entry; frontend app-session deduplication handles repeats.
        ctx_prev = self._context_prompt_last_state
        _CONTEXT_PROMPT_TARGET_STATES = ('gaming', 'casual_browsing', 'focused_work')
        if state != ctx_prev:
            if state in ('gaming', 'casual_browsing'):
                self._context_prompt_pending = {'context': 'play', 'set_at': now}
            elif state == 'focused_work':
                self._context_prompt_pending = {'context': 'work', 'set_at': now}
        # On leaving target states (idle/away/chatting/transitioning/private, etc.), clear stale undrained
        # pending; get_snapshot (treatment kick) may set it, then users leave gaming/work before
        # loop drain. Otherwise the loop pushes an obsolete dialog for an exited context,
        # potentially changing the wrong setting. Target-to-target transitions (gaming<->casual_browsing<->
        # focused_work) still use overwrite above, unaffected.
        if state not in _CONTEXT_PROMPT_TARGET_STATES:
            self._context_prompt_pending = None
        self._context_prompt_last_state = state

        self._last_known_state = state

        # ── Water-break pending ─────────────────────────────────
        # Armed when accumulator crosses threshold AND state is currently
        # focused_work. Stays armed across ticks (no time pin) — the next
        # proactive_chat round in focused_work fires it. If the user
        # leaves focused_work, accumulator resets to 0 (above) which
        # naturally clears the arming condition; we also drop the pending
        # explicitly here for cleanliness.
        if (
            state == 'focused_work'
            and self._work_acc_seconds >= work_break_seconds
        ):
            if self._work_break_pending is None:
                self._work_break_pending = {
                    'set_at': now,
                    'minutes': max(1, int(self._work_acc_seconds / 60)),
                    'app': active_canonical or '',
                }
            else:
                # Refresh minutes (accumulator keeps growing) and app
                # (window may have shifted to a different work app).
                self._work_break_pending['minutes'] = max(
                    1, int(self._work_acc_seconds / 60),
                )
                if active_canonical:
                    self._work_break_pending['app'] = active_canonical
        elif state != 'focused_work' and state != 'transitioning':
            # User left focused work entirely (and isn't mid-flick).
            # Drop pending — accumulator was already reset above.
            self._work_break_pending = None
        # Window expiry as a defense-in-depth: if proactive doesn't fire
        # and the user keeps grinding, the pending stays valid (intent
        # of must-fire) — but if the snapshot pipeline is wedged for
        # >window_seconds and the moment is conceptually gone, reset.
        # ``set_at`` is captured once on first arming and NOT refreshed
        # by the minutes-update branch above, so this expiry check
        # actually bites for any state that holds the pending — most
        # commonly ``transitioning`` lingering past the window. The
        # ``state != 'focused_work'`` gate keeps focused_work itself
        # exempt: as long as the user is actively focused, the pending
        # is canonical and shouldn't time out. CodeRabbit nitpick: PR #1226.
        if (
            self._work_break_pending is not None
            and state != 'focused_work'
            and (now - self._work_break_pending['set_at']) > work_break_window
        ):
            self._work_break_pending = None

    def _build_work_break_pending(self) -> WorkBreakPending | None:
        """Project the internal pending dict into the frozen snapshot type."""
        if self._work_break_pending is None:
            return None
        return WorkBreakPending(
            minutes=self._work_break_pending['minutes'],
            app=self._work_break_pending['app'],
        )

    def _build_anti_slack_pending(self) -> AntiSlackPending | None:
        if self._anti_slack_pending is None:
            return None
        return AntiSlackPending(
            minutes=self._anti_slack_pending['minutes'],
            prev_app=self._anti_slack_pending['prev_app'],
            new_app=self._anti_slack_pending['new_app'],
        )

    def mark_work_break_used(self, *, now: float | None = None) -> None:
        """Reset the water-break accumulator + clear pending after delivery.

        Called from ``main_routers/system_router.py`` once the minimal
        Phase 2 delivery (regular drink/stretch nudge OR the 50% rest+
        game-invite branch) commits successfully. Resets the accumulator
        so the next break is at least ``work_break_minutes`` of
        focused_work away, mirroring the unfinished-thread "used"
        contract.
        """
        # ``now`` accepted for symmetry with other tracker hooks; not
        # actually needed (we just zero out — no timestamp recorded).
        del now
        self._work_acc_seconds = 0.0
        self._work_break_pending = None

    def mark_anti_slack_used(self, *, now: float | None = None) -> None:
        """Stamp anti-slack delivery and start its cooldown.

        Independent of the water-break + mini-game cooldowns so the
        three reminder paths don't accidentally throttle each other.
        """
        ts = now if now is not None else time.time()
        self._anti_slack_last_fired_at = ts
        self._anti_slack_pending = None

    # ── Context dialogs (frontend A/B treatment group) ──────────────────────────────

    def reset_context_prompt_baseline(self) -> None:
        """Clear the context prompt's "previous state" baseline so the next tick counts the current state as a fresh "entry".

        Called at the start of every session (in core.py's experiment-group kick). The
        tracker outlives sessions; without clearing, "gaming when the last session ended,
        still gaming in the new session" would never be detected as an entry and the
        prompt would be missed. Only touches the context-prompt baseline, not the
        break/anti-slack ``_last_known_state``.

        Also clears any leftover pending: if the previous session set a pending but never
        drained it (session ended before the loop ticked), the leftover would be pushed
        as a stale prompt by the new session's first tick. After clearing, the kick's
        following get_snapshot re-sets pending based on the new session's current state.
        """
        self._context_prompt_last_state = None
        self._context_prompt_pending = None

    def set_context_prompt_callback(
        self, callback: Callable[[str], Awaitable[None]] | None
    ) -> None:
        """Inject the async callback that pushes "entered gaming/entertainment or focused work" signals to the frontend.

        Called by core.py after the tracker is built; the callback forwards the signal to
        the frontend over WebSocket. ``callback(context)`` receives 'play'
        (gaming/entertainment) or 'work' (focused work). Pass None to remove the
        callback (e.g. when the session ends).
        """
        self._on_context_prompt = callback

    def set_narration_suppressed_check(
        self, predicate: Callable[[], bool] | None
    ) -> None:
        """Inject the predicate that decides whether activity_guess narration has a live consumer.

        ``predicate()`` returns True when narration currently has no consumer —
        the sole reader (proactive Phase 2) won't act, so computing the
        emotion-tier guess just burns an LLM call with nobody to read it. The
        injector owns the exact conditions (today: the neko is in
        goodbye-silence, OR no client is connected to deliver a proactive turn
        to); the tracker treats the predicate as opaque. The 20s heartbeat keeps
        ticking the rule-based break-reminder / context-prompt logic regardless;
        only the LLM narration step is skipped. Pass None to clear (never suppress).
        """
        self._narration_suppressed_check = predicate

    def _is_narration_suppressed(self) -> bool:
        """Whether this tick should skip the activity_guess LLM (no consumer).

        Fail-open: a missing predicate or a raising one both mean "don't
        suppress" — losing the cost optimization is harmless, but wrongly
        suppressing would silently starve a proactive-on user's narration.
        """
        check = self._narration_suppressed_check
        if check is None:
            return False
        try:
            return bool(check())
        except Exception as e:
            logger.debug(
                '[%s] narration suppressed-check failed, not suppressing: %s',
                self.lanlan_name, e,
            )
            return False

    async def _drain_context_prompt(self) -> None:
        """Push the one-shot context signals accumulated by ``_tick_break_reminders`` to the frontend.

        Only called from the async heartbeat (awaiting the callback requires an async
        context). Consumes one slot per call; push failures are swallowed silently —
        these are telemetry-style prompts, and losing one must not crash the heartbeat.
        """
        pending = self._context_prompt_pending
        if pending is None:
            return
        callback = self._on_context_prompt
        try:
            if callback is None:
                return
            # When builtin mini-games own interaction, gaming describes N.E.K.O's own game window,
            # not a newly opened external game. Pushing again creates a homepage screen-sharing
            # prompt while Electron foregrounds the mini-game, leaving the prompt visible
            # but unclickable. Consume the suppressed signal in finally to avoid replay on game exit.
            # Apply the same suppression during any external route takeover, not just mini-games.
            if is_external_route_active(self.lanlan_name):
                return
            # Read at delivery time so a live settings change applies without restarting.
            # Keep the slot visible while awaiting: a state transition or session reset
            # must still be able to invalidate this signal.
            from utils.preferences import aload_global_conversation_settings
            settings = await aload_global_conversation_settings(strict=True)
            if self._context_prompt_pending is not pending:
                return
            if settings.get('activityContextPromptEnabled', True) is False:
                return
            if is_external_route_active(self.lanlan_name):
                return
            # Claim this signal before the callback yields so concurrent drains cannot repeat it.
            self._context_prompt_pending = None
            await callback(pending['context'])
        except Exception as e:  # noqa: BLE001 - Push failure must not stop the heartbeat.
            logger.debug(
                '[%s] context prompt push failed (%s): %s',
                self.lanlan_name, pending.get('context'), e,
            )
        finally:
            # Consume disabled/failed signals without discarding a newer transition.
            if self._context_prompt_pending is pending:
                self._context_prompt_pending = None

    # ── enrichment kickoff ──────────────────────────────────────

    def kickoff_open_threads_compute(self, lang: str = 'zh') -> None:
        """Spawn an emotion-tier compute of ``open_threads`` if stale.

        Intended call site: top of ``proactive_chat`` Phase 1, in
        parallel with the source-fetch tasks. Returns immediately;
        the result populates the cache by the time Phase 2 reads
        ``get_snapshot``. If the LLM is slow / fails, the cache stays
        on its previous value (potentially empty), which the prompt
        formatter renders or omits accordingly.

        Idempotent in four useful ways:
          * If the rule state is currently ``private`` → skip (no LLM
            calls during privacy lockdown — even the conversation
            buffer might reference sensitive context that was just
            mentioned).
          * If the cache seq matches the current user-message seq, no
            new user has spoken since last compute → skip.
          * If a previous task is still running → skip (don't queue).
          * If conversation buffers are empty → skip (nothing to score).
        """
        # Two privacy gates, OR'd: user-toggled "privacy mode" disables
        # the entire tracker (PR #1024); static-DB ``private`` state means
        # a sensitive app (KeePass etc) is foreground right now even while
        # the user has the tracker on. Either condition skips enrichment
        # — cheap O(1) checks, safe under sync callers.
        if _privacy_mode_active() or self._sm._current_state == 'private':
            return
        if self._open_threads_computed_at_seq == self._conv_seq:
            return
        if self._open_threads_task is not None and not self._open_threads_task.done():
            return
        if not self._user_msg_buffer and not self._ai_msg_buffer:
            return
        self._open_threads_task = asyncio.create_task(
            self._do_open_threads_compute(lang),
            name=f'open_threads_{self.lanlan_name}',
        )

    async def _do_open_threads_compute(self, lang: str) -> None:
        """One-shot LLM call. Updates cache only on parse success.

        In-flight guard: capture ``_conv_seq`` before the LLM call;
        re-check on completion. If new conversation events arrived
        while we were waiting (rev advanced), the result was computed
        from a stale buffer view — discard it. ``_open_threads_computed_at_seq``
        stays at its previous value, so the next ``kickoff`` will see
        the seq mismatch and trigger a fresh compute against the
        current buffer.
        """
        from main_logic.activity.llm_enrichment import call_open_threads
        seen_seq = self._conv_seq
        try:
            result = await call_open_threads(
                user_msgs=list(self._user_msg_buffer),
                ai_msgs=list(self._ai_msg_buffer),
                lang=lang,
            )
        except Exception as e:
            logger.debug('[%s] open_threads compute failed: %s', self.lanlan_name, e)
            return
        if result is None:
            # LLM/parse failure — keep old cache intact, don't bump seq
            # so the next kickoff retries.
            return
        if self._conv_seq != seen_seq:
            # New user/AI message arrived during the LLM call. Our
            # result reflects pre-message state — discard rather than
            # let it shadow the up-to-date buffer until the next tick.
            logger.debug(
                '[%s] open_threads result discarded: seq advanced from %d to %d during LLM call',
                self.lanlan_name, seen_seq, self._conv_seq,
            )
            return
        self._open_threads_cache = result
        self._open_threads_computed_at_seq = seen_seq

    # ── activity_guess background loop ──────────────────────────

    @staticmethod
    def _coarse_activity_sig(snap: ActivitySnapshot) -> tuple:
        """Coarse ``(state, window-category)`` key for the activity_guess gate.

        Deliberately coarser than the exact app: flicking between two
        same-category apps (two IM clients, two browsers) is the same activity
        as far as the narration is concerned, so it must not re-narrate. Shared
        by the heartbeat loop (deciding when to fire) and ``get_snapshot``
        (reading the narration for the current activity), so both agree on the
        key for the same snapshot."""
        return (
            snap.state,
            snap.active_window.category if snap.active_window else None,
        )

    async def _activity_guess_loop(self) -> None:
        """20s tick. Recomputes activity_guess when the activity is fresh.

        Cheap bails first: privacy mode, ``state == 'away'`` (nothing to
        narrate), proactive-chat disabled, narration suppressed. Whatever
        survives is handed to ``ActivityGuessGate.should_fire`` — a coarse
        ``(state, window-category)`` signature with a per-signature exponential
        backoff (BASE → CAP) and a novelty / new-conversation bypass — so
        flicking between the same apps stops re-narrating while a genuinely new
        activity still refreshes at once.

        Failures are silent — the previous cache stays in place until
        the next tick succeeds.
        """
        while True:
            try:
                await asyncio.sleep(_ACTIVITY_GUESS_TICK_SECONDS)
            except asyncio.CancelledError:
                return

            # Privacy mode: no window/process reads or activity LLM calls this tick.
            # Deep-topic candidate is intentionally independent from privacy
            # mode now; it consumes the persisted conversation signal window
            # and owns its own readiness/pending checks.
            if _privacy_mode_active():
                self._last_catalog_game = None
                try:
                    from utils.language_utils import get_global_language, get_global_language_full
                    topic_lang = get_global_language_full() or get_global_language() or 'en'
                except Exception as exc:
                    logger.debug(
                        "[%s] topic language resolve failed in privacy mode: %s",
                        self.lanlan_name,
                        exc,
                    )
                    topic_lang = 'en'
                self._process_topic_candidates_if_ready(
                    lang=topic_lang,
                    now=time.time(),
                )
                continue

            try:
                game_capture_allowed = await asyncio.to_thread(
                    _catalog_game_capture_allowed,
                )
                # Re-check privacy after yielding to the thread pool so no OS
                # window read occurs if privacy mode turned on mid-await.
                if _privacy_mode_active():
                    self._last_catalog_game = None
                    continue
                # Pull a fresh snapshot to compare against.
                ts = time.time()
                sys_snap = self._select_system_snapshot(ts)
                if game_capture_allowed:
                    self._update_catalog_game_cache(sys_snap, now=ts)
                else:
                    self._last_catalog_game = None
                self._sm.update_system(sys_snap)
                self._sm.update_window(
                    observation_from_system(sys_snap, self._sm._prefs),
                    now=ts,
                )
                rule_snap = self._sm.get_snapshot(now=ts)

                # Tick break-reminder accumulator + transition detection
                # every loop iteration regardless of the activity_guess
                # short-circuits below. Without this the accumulator
                # would only advance when proactive_chat queries the
                # snapshot — and a state transition (focused_work →
                # casual_browsing) between two proactive rounds 30 min
                # apart would credit the user with 30 min of focus they
                # weren't actually doing. This is the canonical heartbeat
                # for the break-reminder timers.
                self._tick_break_reminders(rule_snap, now=ts)

                # Drain and push context-dialog pending before away/private bails below,
                # or pending set on entry to away/private could be skipped by continue forever.
                # Games/entertainment/work are never away/private; this early drain is defensive.
                # Sole drain point: heartbeat runs every tick in async context and can await callbacks.
                # get_snapshot also calls _tick_break_reminders and updates _last_known_state;
                # drain sends that pending too, neither missing nor duplicating it.
                await self._drain_context_prompt()

                # Both use full locale codes (#2500 step 2): activity_lang feeds only
                # ``call_activity_guess``, whose ``_normalize_lang`` recognizes zh-TW and
                # ``ACTIVITY_GUESS_PROMPTS`` has a zh-TW template. Short codes give Traditional users
                # Simplified narration; Simplified 'zh-CN' still normalizes to
                # 'zh', preserving behavior.
                from utils.language_utils import get_global_language_full
                activity_lang = get_global_language_full() or 'en'
                topic_lang = activity_lang
                self._process_topic_candidates_if_ready(lang=topic_lang, now=ts)

                # Re-check privacy after awaiting context-prompt callbacks so
                # enabling privacy mid-tick still blocks activity_guess LLM calls.
                if _privacy_mode_active():
                    self._last_catalog_game = None
                    continue

                # Bail on private — explicitly do NOT send sensitive app
                # context (or even surrounding conversation) to the
                # emotion-tier LLM. Existing cached values stay frozen
                # until the user leaves the private app; on resume the
                # state-signature dedup will refresh naturally. Topic
                # candidate processing has already been kicked above.
                if rule_snap.state == 'private':
                    continue

                # With proactive chat disabled, skip activity_guess LLM narration: its sole consumer is proactive Phase 2.
                # Rule-only _tick_break_reminders and context-dialog drain already ran,
                # preserving game/work entry detection. Treatment-triggered loops for dialogs therefore use
                # cheap rule polling without LLM costs when proactive chat is off.
                if not _proactive_chat_enabled():
                    continue

                # Skip activity_guess LLM while goodbye_silent (idle silent neko):
                # its sole consumer proactive Phase 2 bails at entry, leaving narration unread.
                # Rule-based / rate-limited break reminders, context-dialog drain, and topic candidates
                # already ran; this only saves an expensive pointless emotion-tier call.
                # After user wake-up clears goodbye_silent, narration naturally resumes next tick.
                if self._is_narration_suppressed():
                    continue

                # Bail on away — nothing useful to narrate.
                if rule_snap.state == 'away':
                    continue

                # Adaptive-backoff gate. Coarse (state, window-category)
                # signature so flicking between two same-category apps is a
                # no-op; per-signature exponential backoff (BASE → CAP) so
                # oscillating between already-narrated activities decays toward
                # CAP instead of burning one (silent) call every ~40s; a novel
                # signature or a new conversation turn bypasses the backoff and
                # fires now. The narration only describes *what* the user is
                # doing, so a stale narration of an unchanged activity is still
                # accurate — staleness never makes it wrong. See ActivityGuessGate.
                coarse_sig = self._coarse_activity_sig(rule_snap)
                if not self._activity_guess_gate.should_fire(
                    coarse_sig, self._conv_seq, ts,
                ):
                    continue

                # In-flight guard — capture conv_seq + buffer snapshots
                # before the LLM call. Same pattern as
                # ``_do_open_threads_compute``: if a new user/AI message
                # arrives during the await, the result reflects pre-message
                # state and must not overwrite caches built on the newer
                # buffer. Discarding here lets the next tick recompute
                # against the up-to-date state.
                seen_conv_seq = self._conv_seq
                user_msgs_snapshot = list(self._user_msg_buffer)
                ai_msgs_snapshot = list(self._ai_msg_buffer)
                signals = self._snapshot_signals_for_llm(rule_snap, now=ts)
                from main_logic.activity.llm_enrichment import call_activity_guess
                result = await call_activity_guess(
                    snapshot_signals=signals,
                    rule_state=rule_snap.state,
                    user_msgs=user_msgs_snapshot,
                    ai_msgs=ai_msgs_snapshot,
                    lang=activity_lang,
                )
                if result is None:
                    continue
                if self._conv_seq != seen_conv_seq:
                    logger.debug(
                        '[%s] activity_guess result discarded: conv_seq advanced from %d to %d during LLM call',
                        self.lanlan_name, seen_conv_seq, self._conv_seq,
                    )
                    continue
                self._activity_guess_gate.record_fired(
                    coarse_sig, seen_conv_seq, ts,
                    scores=result.get('scores', {}) or {},
                    guess=result.get('guess', '') or '',
                )
            except asyncio.CancelledError:
                return
            except Exception as e:
                # Stay alive — one bad tick shouldn't kill the loop.
                logger.debug('[%s] activity_guess loop tick failed: %s', self.lanlan_name, e)

    def _process_topic_candidates_if_ready(self, *, lang: str, now: float) -> None:
        """Let the topic pool piggyback on the activity heartbeat.

        Candidate analysis has its own dirty/ready/pending checks inside the
        pool. This hook merely supplies the existing 20s cadence, then
        returns immediately so a slow topic analyzer cannot stall the activity
        heartbeat.
        """
        if self._topic_candidate_task is not None and not self._topic_candidate_task.done():
            return
        self._topic_candidate_task = asyncio.create_task(
            self._run_topic_candidates_if_ready(lang=lang, now=now),
            name=f"topic-candidates-{self.lanlan_name}",
        )

    async def _run_topic_candidates_if_ready(self, *, lang: str, now: float) -> None:
        try:
            from main_logic.topic.pipeline import get_topic_hook_pool
            await get_topic_hook_pool().process_ready_topics(
                lanlan_name=self.lanlan_name,
                lang=lang,
                now=now,
            )
        except Exception as exc:
            logger.debug("[%s] topic candidate heartbeat failed: %s", self.lanlan_name, exc)

    async def _purge_topic_candidates_for_privacy(self, *, all_characters: bool = False) -> None:
        """Deprecated compatibility no-op.

        Privacy mode no longer purges or gates the deep-topic signal store.
        """
        del all_characters
        return

    def _refresh_prefs(self) -> None:
        """Pick up live edits to ``user_preferences.json::activity``.

        The preferences loader has its own mtime-based 30s cache, so this
        is cheap (one lock acquisition + identity compare in the common
        path). When the cache reloads, we swap the new prefs into the
        state machine so override lookups (``user_app_overrides`` /
        ``user_title_overrides`` / ``user_game_overrides`` /
        ``skip_probability_overrides``) reflect the user's current
        config without requiring a session restart.

        Threshold values (``away_idle_seconds``, etc.) are intentionally
        NOT re-derived: those are read into instance attributes at
        ``ActivityStateMachine.__init__`` and stay frozen for the
        session. Treating thresholds as session-stable while overrides
        are live is the deliberate split — thresholds are tuning
        constants people set once, overrides are how users react to a
        misclassification right now.
        """
        fresh = get_activity_preferences()
        if fresh is not self._sm._prefs:
            self._sm._prefs = fresh

    def _select_system_snapshot(self, now: float) -> SystemSnapshot:
        """Pick external (frontend-pushed) snapshot when fresh, else local.

        Frontend pushes are expected on a heartbeat — when the heartbeat
        stops (network blip, frontend crash), the cached push goes stale
        and we fall back to the local collector. On remote backends the
        collector reports ``os_signals_available=False``, which the
        state machine and formatter then surface to the prompt as a
        degraded-mode marker.
        """
        ext = self._external_system_snap
        if ext is not None and (now - ext.timestamp) <= _EXTERNAL_SIGNAL_TTL_SECONDS:
            return ext
        return self._collector.snapshot()

    def _snapshot_signals_for_llm(self, snap: ActivitySnapshot, *, now: float) -> dict:
        """Pick the structured fields worth feeding into the prompt.

        Trimmed deliberately — full snapshot has many cross-references
        and timing fields the LLM doesn't need. We pass what's
        observably "what is the user doing on screen + how recent is
        activity", and leave the rest as state-machine internals.

        ``recent_windows`` adds a short trail of the last few foreground apps
        (canonical names + dwell, no titles) so the narration can describe the
        user's activity FLOW rather than only the instantaneous window.
        """
        win = snap.active_window if snap.os_signals_available else None
        idle_seconds = (
            int(snap.system_idle_seconds)
            if snap.os_signals_available and snap.system_idle_seconds is not None
            else None
        )
        return {
            'rule_state': snap.state,
            'active_window': (
                f'{win.canonical} ({win.category}/{win.subcategory})'
                if win and win.canonical else None
            ),
            'window_title': win.title if win else None,
            'recent_windows': (
                self._format_window_trail(now=now)
                if snap.os_signals_available else None
            ),
            'system_idle_seconds': idle_seconds,
            'cpu_avg_30s': round(snap.cpu_avg_30s, 1) if snap.os_signals_available else None,
            'window_switch_rate_5min': (
                snap.window_switch_rate_5min if snap.os_signals_available else None
            ),
            'voice_mode_active': snap.voice_mode_active,
            'time_period': snap.period,
        }

    def _format_window_trail(self, *, now: float) -> str | None:
        """One compact line of the recent foreground-app trail, or None.

        Returns None for a single window (it adds nothing over ``active_window``),
        so the line only appears when there's an actual flow to describe. App
        names only — no titles. Example: ``VS Code 6min -> Chrome 2min -> Slack 40s``.
        """
        trail = self._sm.recent_window_trail(
            now=now,
            limit=_ACTIVITY_GUESS_WINDOW_TRAIL_LIMIT,
            max_age_seconds=_ACTIVITY_GUESS_WINDOW_TRAIL_MAX_AGE_SECONDS,
        )
        if len(trail) < 2:
            return None

        def _dwell(seconds: float) -> str:
            return f'{int(seconds)}s' if seconds < 90 else f'{int(seconds / 60)}min'

        return ' -> '.join(f'{name} {_dwell(d)}' for name, d in trail)

    # ── internals ──────────────────────────────────────────────

    async def _ensure_collector_started(self) -> None:
        if self._collector_started:
            return
        await self._collector.start()
        self._collector_started = True
        # Spin up the activity_guess background loop on first snapshot
        # request. The loop self-throttles (state-signature dedup +
        # anti-thrash interval), so starting it eagerly is cheap.
        self.ensure_activity_guess_loop_started()
        logger.info(
            '[%s] UserActivityTracker started (shared system collector + guess loop)',
            self.lanlan_name,
        )

    def ensure_activity_guess_loop_started(self) -> None:
        """Start the 20s heartbeat without starting OS signal collection."""
        if self._activity_guess_loop_task is None or self._activity_guess_loop_task.done():
            self._activity_guess_loop_task = asyncio.create_task(
                self._activity_guess_loop(),
                name=f'activity_guess_loop_{self.lanlan_name}',
            )
