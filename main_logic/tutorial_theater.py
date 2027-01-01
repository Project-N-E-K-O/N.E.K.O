"""A short-lived tutorial cue and its optional icebreaker. No history or memory writes."""

from __future__ import annotations

import asyncio
import secrets
import time
import weakref
from dataclasses import dataclass
from typing import Callable

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.role_runtime.window import owns_uid
from main_logic.tutorial_chat import Scene
from utils.external_route_registry import is_external_route_locked
from utils.icebreaker_route_state import _get_active_icebreaker_route_state, finalize_icebreaker_route
from utils.theater_activity import is_theater_active

_PLAY_SECONDS = 15 * 60
_CHAT_SECONDS = 5 * 60


@dataclass
class _Ticket:
    name: str
    uid: str
    still_controller: Callable[[object], bool]
    generation: int
    reload_generation: int
    abandon_epoch: int
    session: weakref.ReferenceType | None
    connection_generation: int | None
    serial: int
    token: str
    scene: Scene | None = None
    choice: str = ""
    accepted_at: float = 0
    deadline: float = 0
    timer: asyncio.TimerHandle | None = None

    # One optional three-step conversation, on this exact ticket. Never
    # retain free text, unchosen options, or the complete packaged script.
    episode_id: str = ""
    route: dict | None = None
    path: str = ""
    exchange: dict[str, str] | None = None
    action: int = 0
    speech_id: str = ""

    def reference(self, locale: str) -> str:
        """Share the confirmed facts without claiming the ordinary user turn."""
        from config.prompts.prompts_sys import _loc

        if self.scene is None:
            from config.prompts.prompts_turn_context import (
                TUTORIAL_THEATER, TUTORIAL_TEASE, TUTORIAL_THUNDER,
            )

            choice = _loc(TUTORIAL_TEASE if self.choice == "a" else TUTORIAL_THUNDER, locale)
            reference = _loc(TUTORIAL_THEATER, locale).format(choice=choice)
        else:
            reference = _loc(self.scene.references, locale)
        if self.exchange and locale in self.exchange:
            reference += " " + self.exchange[locale]
        return reference

    def episode_references(self) -> dict[str, str]:
        from config.prompts.prompts_turn_context import TUTORIAL_THEATER

        return {locale: self.reference(locale) for locale in TUTORIAL_THEATER}

    def playing(self, host, action: int) -> bool:
        return (self.action == action and self.route is not None
                and self.route.get("session_id") == self.episode_id
                and self.route is _get_active_icebreaker_route_state(self.name)
                and self.serial == getattr(host, "_user_turn_serial", 0)
                and self.current(host, playing=True))

    def retire_episode(self, host, reason="tutorial_expired"):
        if self.route is not None and self.route is _get_active_icebreaker_route_state(self.name):
            finalize_icebreaker_route(self.name, self.episode_id, reason=reason)
            if host is not None and self.speech_id:
                host._fire_task(interrupt(host, self.speech_id))
        self.route = None

    def arm(self, manager, seconds: int) -> None:
        # Keep no manager or model client alive on account of the timeout.
        owner = weakref.ref(manager)

        def expire():
            host = owner()
            self.retire_episode(host)
            if host is not None and getattr(host, "_tutorial_theater", None) is self:
                host._tutorial_theater = None

        if self.timer is not None:
            self.timer.cancel()
        self.deadline = time.monotonic() + seconds
        self.timer = asyncio.get_running_loop().call_later(seconds, expire)

    def current(self, host, *, withdrawing: bool = False, playing: bool = False) -> bool:
        if (time.monotonic() >= self.deadline or getattr(host, "_tutorial_theater", None) is not self
                or self.reload_generation != getattr(host, "_reload_generation", 0)
                or self.abandon_epoch != getattr(host, "_user_session_abandon_epoch", 0)):
            return False
        try:
            if not self.still_controller(host) or _unavailable(
                host, self.name, self.uid, withdrawing=withdrawing, playing=playing,
            ):
                return False
        except Exception:
            # A retired registry during shutdown cannot disrupt an ordinary reply.
            return False
        generation = host._session_generation
        if self.session is not None:
            return (host.session is not None and self.session() is host.session
                    and self.connection_generation == getattr(host.session, "_connection_generation", None)
                    and generation == self.generation)
        # Idle hosts may create exactly their next session, on this connection.
        if host.session is None:
            return generation == self.generation
        from main_logic.core.session_records import SessionOwner

        # A hot swap can keep the generation and socket. Only the client
        # registered by this start can inherit the idle window's ticket.
        start = host._start_operation
        if (generation != self.generation + 1 or start is None
                or start.generation != generation or start.websocket is not host.websocket
                or not SessionOwner(session=None, start=start).is_current(host)):
            return False
        self.generation = generation
        self.session = weakref.ref(host.session)
        self.connection_generation = getattr(host.session, "_connection_generation", None)
        return True


async def interrupt(host, speech_id: str):
    """Never cancel a successor's speech when a late step exits or times out."""
    if speech_id and host.current_speech_id == speech_id:
        await host.interrupt_mirror_speech(still_owned=lambda: host.current_speech_id == speech_id)


def episode_ticket(host, uid, day, branch, state=None):
    """Before start, only an unused confirmation. Afterwards, only its original route."""
    ticket = getattr(host, "_tutorial_theater", None)
    if (ticket is None or not ticket.choice or ticket.uid != uid
            or ticket.serial != getattr(host, "_user_turn_serial", 0)):
        return None
    scene = ticket.scene
    if (day, branch) != ((scene.day, scene.branch) if scene else (15, ticket.choice.upper())):
        return None
    if state is None:
        if ticket.episode_id or not ticket.current(host):
            return None
    elif ticket.route is not state or not ticket.playing(host, ticket.action):
        return None
    return ticket


def _unavailable(host, name, uid, *, withdrawing=False, playing=False):
    if (not owns_uid(host, name, uid) or getattr(host, "_reload_pending", False)
            or not host._has_connected_websocket()):
        return "host_unavailable"
    # A newly opened route must block new cues but cannot prevent cancellation.
    if not withdrawing:
        occupied = is_external_route_locked(name, exclude_kind="icebreaker") if playing else is_external_route_locked(name)
        if occupied or is_theater_active(name):
            return "route_busy"
    if host.session is None:
        if host.is_active or host._starting_session_count:
            return "host_unavailable"
    elif not isinstance(host.session, OmniOfflineClient):
        return "unsupported_session"
    elif not host.is_active:
        return "host_unavailable"
    return None


def begin(manager, name: str, uid: str, still_controller: Callable[[object], bool], *,
          scene: Scene | None = None) -> dict:
    reason = _unavailable(manager, name, uid)
    if reason or not still_controller(manager):
        return {"ok": False, "reason": reason or "host_unavailable"}
    previous = getattr(manager, "_tutorial_theater", None)
    if previous is not None:
        # An arriving desktop lesson must not replace an open curtain call.
        if (scene is not None and previous.scene is None and (previous.token or previous.choice)
                and previous.serial == getattr(manager, "_user_turn_serial", 0) and previous.current(manager)):
            return {"ok": False, "reason": "route_busy"}
        previous.timer.cancel()
    ticket = _Ticket(
        name=name, uid=uid, still_controller=still_controller, scene=scene,
        generation=manager._session_generation,
        reload_generation=getattr(manager, "_reload_generation", 0),
        abandon_epoch=getattr(manager, "_user_session_abandon_epoch", 0),
        session=weakref.ref(manager.session) if manager.session is not None else None,
        connection_generation=getattr(manager.session, "_connection_generation", None),
        serial=getattr(manager, "_user_turn_serial", 0), token=secrets.token_urlsafe(24),
    )
    manager._tutorial_theater = ticket
    ticket.arm(manager, _PLAY_SECONDS if scene is None else _CHAT_SECONDS)
    return {"ok": True, "ticket": ticket.token, "lanlan_name": name, "character_uid": uid}


def finish(manager, uid: str, token: str, choice: str, *, day: int = 15, completed: bool = True) -> dict:
    ticket = getattr(manager, "_tutorial_theater", None)
    if (ticket is None or type(completed) is not bool or type(day) is not int
            or not ticket.token or not isinstance(token, str) or not token.isascii()
            or not secrets.compare_digest(ticket.token, token)
            or ticket.uid != uid or not ticket.current(manager, withdrawing=not completed)
            or ticket.serial != getattr(manager, "_user_turn_serial", 0)):
        return {"ok": False, "reason": "stale_ticket"}
    if ticket.scene is None:
        if day != 15 or choice not in ("a", "b") or not completed:
            return {"ok": False, "reason": "stale_ticket"}
        ticket.token = ""
    elif (day, choice) != (ticket.scene.day, ticket.scene.branch):
        return {"ok": False, "reason": "stale_ticket"}
    elif not completed:
        ticket.timer.cancel()
        ticket.retire_episode(manager, "tutorial_cancelled")
        manager._tutorial_theater = None
        return {"ok": True, "status": "cancelled", "lanlan_name": ticket.name, "character_uid": uid}
    elif ticket.choice:
        # A daily token remains valid only for withdrawal before the first turn.
        return {"ok": False, "reason": "stale_ticket"}
    ticket.choice = choice
    ticket.accepted_at = time.time()
    ticket.arm(manager, _CHAT_SECONDS)
    return {"ok": True, "status": "pending", "lanlan_name": ticket.name, "character_uid": uid}


def take_reader(manager, session, speech_id, ingress_time):
    """Claim once at genuine user dispatch. Recheck ownership on tool rounds and retries."""
    ticket = getattr(manager, "_tutorial_theater", None)
    if ticket is None or not ticket.choice or ticket.route is not None:
        return None
    serial = ticket.serial + 1
    if (getattr(manager, "_user_turn_serial", 0) != serial or manager.session is not session
            or (ingress_time is not None and ingress_time < ticket.accepted_at)
            or (speech_id and speech_id != manager.current_speech_id) or not ticket.current(manager)):
        return None
    from config.prompts.prompts_sys import normalize_sys_prompt_locale
    reference = ticket.reference(normalize_sys_prompt_locale(manager.user_language))
    ticket.choice = ticket.token = ""

    def read():
        if (manager.session is session and manager._user_turn_serial == serial
                and (not speech_id or manager.current_speech_id == speech_id) and ticket.current(manager)):
            return reference
        return None

    return read
