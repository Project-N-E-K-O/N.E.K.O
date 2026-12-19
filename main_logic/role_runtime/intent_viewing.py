"""Semantic co-view requests. The decision sees capabilities, never video content."""

from __future__ import annotations

import json

from . import settings
from .expression import Turn
from .intent import Offer


def _can_invite(work) -> bool:
    # A tentative selection may be cancelled in the browser. It cannot
    # implicitly end a focus interval or erase a note. Explicit mode
    # controls can still leave work.
    return work is not None and not work.quiet and work.can_leave_work()


def capture(turn: Turn) -> Offer | None:
    owner = turn.owner
    view = owner.component("viewing")
    if view is None or not turn.current():
        return None
    work = owner.component("work")
    controller = getattr(owner.manager, "websocket", None)
    selection = view.selection
    revision = getattr(work, "revision", None)
    extension = settings.browser_extension()
    options = {}
    readers = {}
    if (turn.source == "text" and extension and controller is not None and _can_invite(work)
            and getattr(owner.manager, "session", None) is not None):
        options["viewing_invite"] = "Invite this role to co-watch a video. Requires separate browser confirmation."
    if turn.can_read_advice:
        for action, description in (
            ("viewing_position", "Recall last reported video position, not plot."),
            ("viewing_replay", "Recall the comment the role just displayed during playback."),
        ):
            reader = view.reader(turn, action, card=True)
            if reader is not None:
                options[action] = description
                readers[action] = reader
    if not options:
        return None

    async def apply(action: str, args: dict, source: str) -> str | None:
        if (source != "request" or args != {} or action not in options
                or not turn.current() or owner.component("viewing") is not view
                or view.selection != selection or getattr(owner.manager, "websocket", None) is not controller):
            return None
        if action == "viewing_invite":
            if (owner.component("work") is work and work.revision == revision and _can_invite(work)
                    and settings.browser_extension() == extension):
                work.select("game", invited=True)
                view.invite(turn)
            return None
        value = readers[action]()
        if not value:
            return None
        fact = json.loads(value)["character_activity"]
        if action == "viewing_replay":
            return "“" + fact["last_displayed_video_quip"] + "”"
        minutes, seconds = divmod(int(fact["last_reported_video_position_s"]), 60)
        return f"⏱ {minutes:02d}:{seconds:02d}"

    # Both players bind a readable quip to the turn immediately after display.
    # Progress reports may help with context, but do not buy another decision.
    event = (selection, turn.revision - 1) if "viewing_replay" in readers else None
    return Offer(options, "", apply, focus=bool(readers), event=event)
