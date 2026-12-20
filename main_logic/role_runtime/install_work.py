"""Per-role mode and timer registered on enabled role sessions only."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time

from main_logic import desk_intent
from main_logic.work_session import WorkSession

from . import work_note
from .work_feedback import Feedback
from .work_music import listening


# Minimum spacing of *optional* leisure candidates, never a timer or a target.
_OPENING_GAP = {"steady": 45.0, "active": 15.0}


async def selected(feature: str) -> bool | None:
    """Return the effective choice, or None if committed settings could not be read."""
    from utils.conversation_settings_constants import WORK_COMPANION_KEYS
    switch = {"focus": "NEKO_FOCUS_TIMER", "hobbies": "NEKO_HOBBIES"}[feature]
    choice = os.getenv(switch)
    if choice not in (None, "1"):
        return False
    try:
        from utils.preferences import aload_global_conversation_settings

        if feature == "hobbies" and choice is None:
            choices = await aload_global_conversation_settings(strict=True, work_default=True)
        else:
            choices = await aload_global_conversation_settings(strict=True)
    except Exception:
        return None
    default = feature == "focus" or choice == "1"
    return choices.get(WORK_COMPANION_KEYS[feature], default) is True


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


class WorkDesk:
    """Mode changes, timer transitions and role retirement share one clock."""

    def __init__(self, owner, *, clock=time.monotonic):
        self.owner = owner
        self.clock = clock
        self.timer = WorkSession(clock=clock)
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
            level = "quiet" if pace == "quiet" else self._pace or pace or level
            if length == "default":
                length = shorter or {"restful": "brief", "playful": "natural"}.get(mood, length)
        if self.quiet or self.mode == "work":
            level = "quiet"
        return dict(mode=self.mode, quiet=self.quiet, invited=self.invited,
                    initiative=level, length=length, work=work)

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
            self._notify = asyncio.create_task(self._alert(phase, current, reminder))

    async def _alert(self, phase, current, reminder):
        message = await asyncio.to_thread(_notice, self.owner.manager, phase)
        if reminder is not None:
            item, reserved = reminder
            extra = await asyncio.to_thread(work_note._reply, self.owner.manager, "return")
            if item.reminder == reserved and self.timer.bookmark is item and item.current(self):
                item.reminder = None
                message += "\n" + extra
        if not self._closed and self.owner.current() and current() and not self.quiet:
            await self.owner.manager.send_status(message)

    def _cancel_pending(self):
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def select(self, mode: str, *, invited=False):
        if self._closed or not self.owner.current():
            return
        if mode not in ("work", "leisure", "game"):
            raise ValueError("unknown mode")
        self._cancel_pending()
        if self.mode == mode and self.invited == invited:
            return
        if self.mode == "work":
            self.timer.clear_bookmark()
            self.timer.sit()
        self._feedback = Feedback()
        self.mode, self.invited = mode, invited
        self._change()

    def control(self, op: str, value=None):
        if self._closed or not self.owner.current():
            return
        if op == "initiative" and value in ("quiet", "steady", "active", "default"):
            self._feedback.clear_level()
            self._pace = None if value == "default" else value
        elif op == "quiet" and type(value) is bool:
            self.quiet = value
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

    async def _start(self, phase):
        if not await selected("focus") or self._closed or not self.owner.current():
            return
        self._pending = None
        self.mode, self.invited = "work", False
        self.timer.start(phase, remind=True)
        self._change()

    def prepare(self, turn):
        if not turn.current() or self._closed:
            return None
        intent = desk_intent.parse(turn.text)
        if turn.source == "text" and turn.revision != self._last_command:
            self._last_command = turn.revision
            if intent in desk_intent.MODE_INTENTS:
                game = intent in desk_intent.GAME_INTENTS
                self.select("game" if game else intent, invited=game and intent != "game")
            elif intent in desk_intent.LENGTH_INTENTS:
                self.control("length", desk_intent.LENGTH_INTENTS[intent])
            elif intent in ("focus", "rest"):
                self._cancel_pending()
                self._pending = asyncio.create_task(self._start(intent))
            elif intent == "stop_timer":
                self._cancel_pending()
                if self.mode == "work":
                    self.control("sit")
            elif self.mode == "leisure" and self._feedback.accept(turn.text, self.clock()):
                self.revision += 1
        if self.mode is None and self.length == "default" and intent not in desk_intent.TIMER_INTENTS:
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
                                         else "running" if work and work["remind"] and work["phase"] == intent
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
        for handle in (self._pending, self._wake, self._notify):
            if handle is not None:
                handle.cancel()
        self.timer.clear_bookmark()
        self.timer.sit()


async def try_local_read(owner, text: str, *, on_dispatch_attempted=None) -> bool:
    """Dispatch a whole local instruction once, before a model turn begins."""
    work = owner.component("work")
    if work is None or not isinstance(text, str):
        return False
    if await work_note.consume(work, text, selected, on_dispatch_attempted=on_dispatch_attempted):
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
