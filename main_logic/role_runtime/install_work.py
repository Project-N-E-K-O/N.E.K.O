"""Per-role mode and timer registered on enabled role sessions only."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time

from main_logic import desk_intent
from main_logic.work_session import WorkSession

from . import actions, settings, work_note
from .runtime import unavailable
from .work_feedback import Feedback, correction
from .work_music import listening


# Minimum spacing of *optional* leisure candidates, never a timer or a target.
_OPENING_GAP = {"steady": 45.0, "active": 15.0}

_DESK_REQUESTS = frozenset({
    *desk_intent.MODE_INTENTS, *desk_intent.TIMER_INTENTS, *desk_intent.LENGTH_INTENTS,
    *desk_intent.PREFERENCE_CONTROLS, "read", "pause_proactive", "resume_proactive", "quiet_off",
})


_SWITCHES = {"focus": "NEKO_FOCUS_TIMER", "hobbies": "NEKO_HOBBIES"}


def locked(feature: str) -> bool:
    """A non-default override other than '1' explicitly disables this feature."""
    return os.getenv(_SWITCHES[feature]) not in (None, "1")


def resolve_choice(feature: str, choices) -> bool:
    """Apply the environment override to an already loaded settings snapshot."""
    from utils.conversation_settings_constants import WORK_COMPANION_KEYS

    default = feature == "focus" or os.getenv(_SWITCHES[feature]) == "1"
    return not locked(feature) and choices.get(WORK_COMPANION_KEYS[feature], default) is True


async def selected(feature: str) -> bool | None:
    """Return the effective choice, or None if committed settings could not be read."""
    if locked(feature):
        return False
    try:
        from utils.preferences import aload_global_conversation_settings

        if feature == "hobbies" and os.getenv(_SWITCHES[feature]) is None:
            choices = await aload_global_conversation_settings(strict=True, work_default=True)
        else:
            choices = await aload_global_conversation_settings(strict=True)
    except Exception:
        return None
    return resolve_choice(feature, choices)


def _notice(manager, phase):
    from utils.locale_text import get_locale_text

    return get_locale_text(
        getattr(manager, "user_language", None),
        f"companionSession.workTimer.{phase}Done",
        "Focus time is up." if phase == "focus" else "Break’s over.",
    )


def observe_stage(owner, source: str) -> None:
    observe = getattr(owner.component("reviews"), "observe", None)
    if observe is not None:
        observe("stage_time", source=source)


async def send_action_state(manager, websocket):
    """Send a role-only desktop snapshot, including to a newly connected reader."""
    # A paused runtime hides its components. That is not a release of quiet
    # mode. The next live controller will publish the authoritative snapshot.
    if unavailable(manager):
        return
    owner = getattr(manager, "_role_runtime", None)
    work = owner.component("work") if owner is not None else None
    if work is not None and websocket is not None and getattr(manager, "websocket", None) is websocket:
        # Both reconnect and promotion bind the live desk here. A reader
        # gets the same quiet snapshot without starting any work.
        from . import life_settings

        life_settings.resume_creation(owner)
    quiet = work._sync_quiet(snapshot=websocket) if work is not None else False
    await _send_quiet(manager, websocket, quiet)


async def _send_quiet(manager, websocket, quiet):
    from config.ws_events import WsEventType

    try:
        await websocket.send_json(WsEventType.ROLE_ACTION_STATE.frame(
            lanlan_name=manager.lanlan_name, quiet=quiet,
        ))
    except Exception:
        # Best effort. Reconnecting always gets a fresh snapshot.
        pass


class WorkDesk:
    """Mode changes, timer transitions and role retirement share one clock."""

    def __init__(self, owner, *, clock=time.monotonic):
        self.owner = owner
        self.clock = clock
        self.timer = WorkSession(clock=clock)
        self._ambient_context = settings.full_enabled()
        self.revision = 0
        self.mode = None
        self.quiet = self.invited = False
        self.length = "default"
        self._feedback = Feedback()
        self._pace = self._affect = None
        self._last_opening = None
        self._observed = self._expires = 0.0
        self._wake = self._notify = self._pending = None
        self._closed = False
        self._last_command = None
        self._started_revision = None
        self._desktop_quiet = False
        self._quiet_wake = self._desktop_task = None
        self._withdraw = None
        self._deadline = self._alert_interval = None

    def observe(self, disposition: str | None) -> None:
        """Use a confirmed role observation only. User mood is a distinct signal."""
        if disposition not in (None, "playful", "restful"):
            raise ValueError("unknown role disposition")
        self._affect = disposition
        self._observed = self.clock()
        self._expires = self._observed + 90.0
        self.revision += 1

    def disposition(self) -> str | None:
        # Compare with the stored start: (start + 90) - 90 can round above start,
        # which would hide a reading made on the same clock tick.
        return self._affect if self._observed <= self.clock() < self._expires else None

    def _distressed(self) -> bool:
        # Only a strong, already available reading can delay optional chatter.
        # It is the user's signal, never a report of the character's own mood.
        reading = getattr(getattr(self.owner.manager, "_master_emotion", None), "latest", None)
        if reading is None:
            return False
        from config import MESSAGE_REACTION_CONFIDENCE_THRESHOLD as threshold

        valence = getattr(reading, "valence", None)
        confidence = getattr(reading, "confidence", None)
        return (type(valence) in (float, int) and type(confidence) in (float, int)
                and -1 <= valence <= -threshold and threshold <= confidence <= 1)

    def read(self) -> dict:
        work = None
        if self.mode == "work":
            state = self.timer.read()
            work = dict(phase=state.phase, remaining_s=state.remaining_s,
                        paused=state.paused, focus_s=state.focus_s, remind=self.timer.remind)
        level = "active" if self.invited else "steady"
        length = self.length
        if self.mode == "leisure":
            pace, shorter = self._feedback.current(self.clock())
            mood = self.disposition()
            if mood == "restful" or self._distressed():
                level = "quiet"
            elif mood == "playful":
                level = "active"
            # Declining more frequent openings caps the automatic level.
            if pace == "steady" and level == "quiet":
                pace = None
            level = self._pace or pace or level
            if length == "default":
                length = shorter or {"restful": "brief", "playful": "natural"}.get(mood, length)
        if self._silenced(self.clock()):
            level = "quiet"
        return dict(mode=self.mode, quiet=self.quiet, invited=self.invited,
                    initiative=level, length=length, work=work)

    def _silenced(self, now):
        # Emotion can delay optional conversation. It cannot mute a device.
        return (self.quiet or self.mode == "work" or self._pace == "quiet"
                or self._feedback.quiet_until(now) is not None)

    def _sync_quiet(self, *, snapshot=None):
        """Publish transitions, and schedule just one wake for a temporary pause."""
        now = self.clock()
        quiet = self._silenced(now)
        if self._quiet_wake is not None:
            self._quiet_wake.cancel()
            self._quiet_wake = None
        socket = getattr(self.owner.manager, "websocket", None)
        if socket is None or self._closed or not self.owner.current():
            return quiet
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return quiet
        until = self._feedback.quiet_until(now)
        if until is not None:
            self._quiet_wake = loop.call_later(until - now, self._sync_quiet)
        changed = self._desktop_quiet != quiet
        self._desktop_quiet = quiet
        if changed and snapshot is not socket and (
                self._desktop_task is None or self._desktop_task.done()):
            self._desktop_task = loop.create_task(self._publish_quiet())
        return quiet

    async def _publish_quiet(self):
        while not self._closed and self.owner.current():
            socket = getattr(self.owner.manager, "websocket", None)
            if socket is None:
                break
            quiet = self._desktop_quiet
            await _send_quiet(self.owner.manager, socket, quiet)
            if self._desktop_quiet == quiet:
                break

    def claim_opening(self, level: str) -> bool:
        """Reserve a candidate on this role's loop, not a check or a delivery."""
        now = self.clock()
        if self._last_opening is not None and 0 <= now - self._last_opening < _OPENING_GAP[level]:
            return False
        self._last_opening = now
        return True

    def _change(self) -> None:
        """Publish a single work boundary, including a late timer deadline."""
        if self._wake is not None:
            self._wake.cancel()
            self._wake = None
        now = self.clock()
        state = self.timer.read()
        until = min(self._deadline, now) if self._deadline is not None else now
        working = self.mode == "work" and not state.paused and state.phase != "rest"
        self._deadline = state.deadline
        self._alert_interval = self.timer.interval()
        if state.deadline is not None:
            loop = asyncio.get_running_loop()
            self._wake = loop.call_later(max(0, state.deadline - now), self._elapsed)
        life = self.owner.component("life")
        if life is not None:
            life.transition(until, working, state.deadline)
        self.revision += 1
        observe_stage(self.owner, "brainstem")
        if life is not None:
            from . import life_planning

            life_planning.refresh(self.owner, source="brainstem")

    def _elapsed(self) -> None:
        if self._closed:
            return
        if not self.owner.current():
            # A reload pauses the attached role. Only retry while the original
            # reminder is still pending. WorkSession owns its expiry.
            if self._wake is not None:
                self._wake.cancel()
                self._wake = None
                if self.owner._attached() and self.timer.timer_in_use():
                    self._wake = asyncio.get_running_loop().call_later(0.5, self._elapsed)
            return
        interval = self._alert_interval
        self._change()
        alert = self.timer.claim_alert()
        if alert is not None and not self.quiet:
            phase, current = alert
            reminder = work_note.reminder(self, interval) if phase == "focus" else None
            ticket = actions.capture(self.owner.manager, "work", source="reminder", scope="role")
            self._notify = asyncio.create_task(self._alert(phase, current, reminder, ticket))

    async def _alert(self, phase, current, reminder, ticket):
        message = await asyncio.to_thread(_notice, self.owner.manager, phase)
        if reminder is not None:
            extra = await asyncio.to_thread(work_note._reply, self.owner.manager, "return")
            if work_note.take_reminder(self, reminder):
                message += "\n" + extra
        if not self._closed and current() and not self.quiet and ticket.claim():
            delivered = False
            try:
                delivered = await self.owner.manager.send_status(message)
            finally:
                ticket.finish("done" if delivered else "failed")

    def _cancel_pending(self):
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def _apply(self, change, *args, ticket=None):
        """Only explicit controls reach this synchronous commit point."""
        if self._closed or not self.owner.current():
            return False
        if ticket is None:
            ticket = actions.capture(self.owner.manager, "work")
        if ticket.owner is not self.owner or not ticket.claim():
            return False
        changed = False
        try:
            change(*args)
            changed = True
            self._sync_quiet()
            return True
        finally:
            ticket.finish("done" if changed else "failed")

    def select(self, mode: str, *, invited=False):
        return self._apply(self._select, mode, invited)

    def _select(self, mode, invited):
        if mode not in ("work", "leisure", "game"):
            raise ValueError("unknown mode")
        self._cancel_pending()
        if self.mode == mode and self.invited == invited:
            # The timer can still be running after a studio slot was refused.
            # A new explicit work request may retry without resetting the timer.
            if mode == "work" and (life := self.owner.component("life")) is not None:
                life.ensure_work()
            return
        if self.mode == "work":
            self.timer.clear_bookmark()
            self.timer.sit()
        self._feedback = Feedback()
        self.mode, self.invited = mode, invited
        self._change()

    def control(self, op: str, value=None):
        return self._apply(self._control, op, value)

    def _control(self, op, value):
        if op == "initiative" and value in ("quiet", "steady", "active", "default"):
            self._feedback.clear_level()
            self._pace = None if value == "default" else value
        elif op == "quiet" and type(value) is bool:
            self.quiet = value
        elif op == "feedback":
            self._feedback.apply(value, self.clock())
        elif op == "length" and value in desk_intent.LENGTH_INTENTS.values():
            self._feedback.clear_length()
            self.length = value
        elif op in ("pause", "resume", "sit") and self.mode == "work":
            self._cancel_pending()
            getattr(self.timer, op)()
            self._change()
            return
        else:
            raise ValueError("invalid desk control")
        self.revision += 1

    async def _start(self, phase, ticket):
        if ticket.current() and await selected("focus"):
            self._apply(self._begin_interval, phase, ticket=ticket)

    def _begin_interval(self, phase):
        if self.mode != "work":
            self._feedback = Feedback()
        self.mode, self.invited = "work", False
        self.timer.start(phase, remind=True)
        self._started_revision = self.owner.input_revision
        self._pending = None
        self._change()

    def prepare(self, turn):
        if not turn.current() or self._closed:
            return None
        intent = desk_intent.parse(turn.text)
        feedback_applied = False
        if turn.source == "text" and turn.revision != self._last_command:
            self._last_command = turn.revision
            if intent in desk_intent.MODE_INTENTS:
                game = intent in desk_intent.GAME_INTENTS
                self.select("game" if game else intent, invited=game and intent != "game")
            elif intent in desk_intent.LENGTH_INTENTS:
                self.control("length", desk_intent.LENGTH_INTENTS[intent])
            elif intent in ("focus", "rest"):
                self._cancel_pending()
                ticket = actions.capture(self.owner.manager, "work")
                self._pending = asyncio.create_task(self._start(intent, ticket))
            elif intent in ("stop_timer", "pause_timer", "resume_timer"):
                if self.mode == "work":
                    self.control({"stop_timer": "sit", "pause_timer": "pause", "resume_timer": "resume"}[intent])
                elif intent == "stop_timer":
                    self._cancel_pending()
            elif intent in ("pause_proactive", "resume_proactive"):
                self.control("feedback", ("less" if intent == "pause_proactive" else "resume", None, None))
            elif intent == "quiet_off":
                self.control("quiet", False)
            elif self.mode == "leisure" and (change := correction(turn.text)):
                feedback_applied = self.control("feedback", change)
        # Always keep the local mode, timer and preferences. Only explicit
        # opt-in includes them as background on unrelated turns.
        if not self._ambient_context and intent not in _DESK_REQUESTS and not feedback_applied:
            return None
        if (self.mode is None and self.length == "default" and intent not in desk_intent.TIMER_INTENTS
                and intent not in ("pause_proactive", "resume_proactive", "quiet_off")):
            return None

        def read():
            if not turn.current() or self._closed:
                return None
            view = self.read()
            work = view.pop("work")
            if work:
                if track := listening(self.owner.manager):
                    view["listening"] = track
                remaining = work["remaining_s"]
                view.update(phase=work["phase"], paused=work["paused"],
                            remaining_s=None if remaining is None else math.ceil(remaining),
                            focus_s=int(work["focus_s"]), alert=work["remind"])
            # Reuse only a live, completed reading. Never forward a quote, label
            # the user, start an analysis or treat user mood as the role's mood.
            reading = getattr(getattr(self.owner.manager, "_master_emotion", None), "latest", None)
            if reading is not None:
                axes = (reading.valence, reading.arousal, reading.confidence)
                if all(type(axis) in (int, float) and math.isfinite(axis) for axis in axes):
                    view["user_affect"] = dict(zip(("valence", "arousal", "confidence"),
                                                   (round(axis, 2) for axis in axes)))
            if intent in ("focus", "rest") and turn.source == "text":
                view["timer_request"] = ("pending" if self._pending and not self._pending.done()
                                         else "running" if self._started_revision == turn.revision and work
                                         and work["remind"] and work["phase"] == intent
                                         else "not_started")
            return json.dumps(view, separators=(",", ":"))

        return read

    def session_ended(self, session):
        item = self.timer.bookmark
        if item is not None and item.session is session:
            self.timer.clear_bookmark()

    def revoke(self):
        self._closed = True
        if self._withdraw:
            self._withdraw()
        for handle in (self._pending, self._wake, self._notify, self._quiet_wake, self._desktop_task):
            if handle is not None:
                handle.cancel()
        self.timer.clear_bookmark()
        self.timer.sit()


async def try_local_read(owner, text: str, *, controller=None, on_dispatch_attempted=None) -> bool:
    """Dispatch a whole local instruction once, before a model turn begins."""
    work = owner.component("work")
    if work is None or not isinstance(text, str):
        return False
    if await work_note.consume(
        work, text, selected, controller=controller, on_dispatch_attempted=on_dispatch_attempted,
    ):
        return True
    read = getattr(owner.component("life"), "try_local_read", None)
    handled = bool(read and await read(text))
    if handled and callable(on_dispatch_attempted):
        on_dispatch_attempted()
    return handled


def install(owner) -> None:
    from .expression import register

    if owner.current() and owner.component("work") is None:
        desk = owner.attach("work", WorkDesk(owner))
        desk._withdraw = register(owner, "work", desk.prepare, priority=50, background=True)
