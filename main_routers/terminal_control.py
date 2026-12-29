"""Multi-terminal input ownership for the main ``/ws/{lanlan_name}`` endpoint.

Several frontends (a browser tab, the separate ``/chat_full`` page, a headless
debug browser, the desktop shell) can connect to the same character at once.
Exactly one of them -- the *controller* -- owns input; the others are
*read-only*: they see a copy of the controller's display traffic and may only
ask for control. Asking is a queue, not a grab: the controller is asked first
whether it can hand over, finishes the turn it is in, and only then is the
handover done.

This module keeps the roster per character name in a module-level dict (like
``_ws_active_count`` in ``websocket_router``), never on the session manager:
saving character settings rebuilds the manager and carries over only its
``websocket`` field.

A single terminal keeps the original path by default. With role actions
enabled, each grant of input control sends one private action_scope frame
on the controlling socket. No mirror or polling is needed for this.

Wire protocol (other control frames require two or more terminals):

* server -> terminal: ``{"type": "terminal_control", "event": ...}`` with
  ``event`` one of ``action_scope`` (controller only), ``role`` (``role``: ``readonly`` / ``controller``, optional
  ``tid``), ``check`` (``check_id``, ``phase``: ``request`` / ``final``),
  ``check_cancel``, ``handover_pending``, ``handover_cleared``, ``queue``
  (``state``: ``queued`` / ``confirming``) and ``denied`` (``reason``:
  ``busy`` / ``declined`` / ``theater`` / ``game`` / ``another_request``).
  Only one terminal may ask at a time; a second one is denied with
  ``another_request`` and asks again once the first request is settled.
* terminal -> server: ``{"action": "terminal_control", "op": ...}`` with
  ``op`` one of ``request``, ``take_now``, ``cancel`` (read-only terminals),
  ``check_reply`` (controller; ``check_id``, ``answer``: ``ok`` / ``busy``
  / ``confirming`` / ``declined``) and ``sync`` (a page that was locked asks
  for its current role after reconnecting; answered with a ``role`` frame;
  with ``initial`` a desktop chat window asks once on opening, answered
  only when its connection is read-only, or with ``handover_pending`` when
  it is the controller already handing over).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import itertools
import json
import re
import time
import uuid
import weakref
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from config.session_settings import role_runtime_enabled
from config.ws_events import WsEventType
from main_logic.input_frames import (
    IMAGE_INPUT_TYPES as _ATTACHMENT_INPUT_TYPES,
    TEXT_SESSION_INPUT_TYPES as _TEXT_INPUT_TYPES,
    is_live_share_frame as _is_live_share_frame,
)
from main_logic.role_runtime import window
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

CONTROL_TYPE = "terminal_control"

ROLE_CONTROLLER = "controller"
ROLE_READONLY = "readonly"
# A connection replaced by a newer connection of the same terminal (same page
# reconnecting, or a refresh while the old socket is still open). The router
# keeps its historical superseded-socket handling for it.
ROLE_SUPERSEDED = "superseded"
ROLE_GONE = "gone"
# A read-only terminal disconnected by the server because it could not keep up,
# while its socket is still closing: it gets no more copies, but its own
# frames and its departure are still handled as a read-only terminal's.
ROLE_CLOSING = "closing"


# Text frames sent to the controller's socket are copied to every read-only
# terminal, unchanged, except the ones below. Default copy: a display frame
# added later reaches read-only pages without being listed anywhere. What a
# copied frame can make a read-only page do is bounded by its page lock:
# writes to the server, socket actions and screen / microphone capture are
# refused there. Not copied: what drives this one device or this connection
# (sound, music, game windows, VMC, the microphone, screenshots, heartbeat),
# session control that would make a read-only page act on the controller's
# session, and what already reaches read-only pages another way.
UNMIRRORED_TYPES = frozenset({
    # Already sent to every connection, read-only pages included.
    "chat_avatar_changed",
    "user_avatar_changed",
    "conversation_settings_changed",
    # Copied by its own path (emotion.py calls mirror_emotion).
    "emotion",
    # The multi-terminal protocol itself, sent per terminal.
    CONTROL_TYPE,
    # Per connection: the reply to this socket's own ping.
    "pong",
    # A local studio snapshot and its actions belong to one controlling page.
    "life_surface",
    # Status codes change local state (e.g. stop recording).
    "status",
    # The controller's own input, microphone and screenshots.
    "browser_pairing",
    "activity_context_prompt",
    "avatar_interaction_ack",
    "reviewed_input_activity",
    "auto_close_mic",
    "request_screenshot",
    "request_screen_inspection",
    "cozy_audio",
})
UNMIRRORED_TYPE_PREFIXES = (
    "audio_",           # speech audio
    "session_",         # session control of the controller's input panel
    "capture_bridge_",  # screen capture on the controller only (privacy)
    "screen_share_",    # the controller's own screen share
    "music_",           # music playback (the music tool also sends it itself)
    "jukebox_",
    "game_",            # game windows and game speech
    "vmc_",             # VMC is driven by the controller's page
)
# Visit frames are copied only to sockets that passed visit_bind.
VISIT_TYPE_PREFIX = "visit_"

CHECK_REPLY_TIMEOUT_S = 5.0
HANDOVER_CAP_S = 120.0
IDLE_POLL_S = 1.0
RESERVATION_S = 10.0
# How many more periods a lapsed reservation waits while only pages about to
# reload are here. A page that never reloads (a throttled background tab) must
# not keep the timer going: after these the reservation is dropped. Pages that
# connected before the reload still cannot ask (see _request); once one has
# reloaded, control goes as when nothing is reserved.
RESERVATION_EXTENSIONS_MAX = 3
VOICE_REPLY_WAIT_S = 10.0
END_SESSION_WAIT_S = 5.0
START_WAIT_S = 10.0
QUEUE_MAX = 1000
SEND_TIMEOUT_S = 10.0
CLOSE_TIMEOUT_S = 2.0
CLOSE_CODE_TRY_AGAIN = 1013
_SEEN_TIDS_MAX = 64
# A typed send with no session running goes out as start_session first; its
# stream_data follows only once the session is up, seconds later. The user has
# already sent the turn by then, so the controller is not idle in between and
# that stream_data still goes through while handing over. TEXT_OPENING_S bounds
# a start_session whose text never follows; REPLY_START_GRACE_S covers the
# moment between an accepted stream_data and the reply being marked in progress.
TEXT_OPENING_S = 20.0
REPLY_START_GRACE_S = 3.0
_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_connect_seq = itertools.count(1)
_bg_tasks: set[asyncio.Task] = set()
# Set inside every pump task: what a pump sends (control frames, copies) is
# never itself copied, even once its socket has become the controller's.
_in_pump: contextvars.ContextVar[bool] = contextvars.ContextVar("neko_terminal_pump", default=False)


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


def _clean_id(value: Any) -> str:
    if isinstance(value, str) and _ID_RE.match(value):
        return value
    return ""


def read_identity(websocket: Any) -> tuple[str, str]:
    """Return ``(tid, pid)`` from the connection URL; ``""`` when absent or invalid."""
    params = getattr(websocket, "query_params", None)
    if params is None:
        return "", ""
    try:
        return _clean_id(params.get("tid")), _clean_id(params.get("pid"))
    except Exception:
        return "", ""


@dataclass(eq=False)
class Terminal:
    lanlan_name: str
    websocket: Any
    session_uuid: uuid.UUID
    tid: str
    pid: str
    role: str
    seq: int
    on_demoted: Callable[[], Awaitable[None]] | None = None
    on_promoted: Callable[[], Awaitable[None]] | None = None
    queue: asyncio.Queue | None = None
    pump: asyncio.Task | None = None
    kicked_logged: bool = False
    # Keep the departure role across same-page replacement and early expiry.
    # Only a controller's disconnect affects the next greeting.
    left_as_reader: bool = False
    expiry_recovery: asyncio.Task | None = None
    # Carried only by a real queue transfer, never inferred from a page ID.
    queue_origin: tuple[uuid.UUID, str] | None = None
    # An invalidated reader can participate normally on a published profile.
    awaiting_profile: bool = False
    # Only this connection saw the old request card. A click can be in
    # flight until this vacancy is filled or superseded.
    withdrawable_gen: int | None = None
    # Closed here because its frames could not get through (queue full, send
    # timeout); the page reconnects as itself.
    closing: bool = False

    @property
    def alive(self) -> bool:
        return self.role in (ROLE_CONTROLLER, ROLE_READONLY)


@dataclass(eq=False)
class _Reservation:
    kind: str  # "tid" or "pid"
    value: str
    expires_at: float
    # Recorded from a character switch or a config reload, both of which make
    # every terminal reconnect: the reserved terminal must win even if another
    # one happens to reconnect first.
    strict: bool
    extensions: int = 0

    def matches(self, terminal: Terminal) -> bool:
        if not self.value:
            return False
        return (terminal.tid if self.kind == "tid" else terminal.pid) == self.value


@dataclass(eq=False)
class _Check:
    check_id: int
    phase: str  # "request" or "final"
    state: str = "asking"  # "asking" or "confirming"
    timer: asyncio.TimerHandle | None = None


@dataclass(eq=False)
class _Roster:
    lanlan_name: str
    terminals: list[Terminal] = field(default_factory=list)
    holder: Terminal | None = None
    session_id_map: Any = None
    session_manager: Any = None
    loop: asyncio.AbstractEventLoop | None = None
    reservation: _Reservation | None = None
    reservation_timer: asyncio.TimerHandle | None = None
    seen_tids: list[str] = field(default_factory=list)
    # pid of a page displaced by a same-tid connection -> the displacing one.
    displaced: dict[str, Terminal] = field(default_factory=dict)
    waiting: list[Terminal] = field(default_factory=list)
    check: _Check | None = None
    check_seq: int = 0
    # The controller that answered "confirming" and has not answered since:
    # its page may still be held by the dialog asking its user, so its silence
    # on a later check is no "ok".
    confirming_holder: Terminal | None = None
    approved: bool = False  # first check passed: the holder is handing over
    take_now: bool = False
    cycle_started: float = 0.0
    poll_task: asyncio.Task | None = None
    # Non-None while a handover owns the slot. Expiry can wait for its exit.
    switching: asyncio.Event | None = None
    # A send the controller has begun (see TEXT_OPENING_S): monotonic deadline,
    # and whether its text is still to come after a start_session.
    opening_until: float = 0.0
    opening_waits_text: bool = False
    # The page whose start_session opened it: a text still to come belongs to
    # that page only.
    opening_pid: str = ""
    # Connection sequence number taken when reload_page last went out.
    reload_seq: int = 0
    # Abandon a waiting handover on cancellation, denial, reload, character
    # switch or a new holder taking the vacant slot, even if it leaves again.
    handover_gen: int = 0
    # A vacancy check ran before its readers' replacement profile arrived.
    profile_vacancy_gen: int | None = None
    # A reconnect of the same page cannot revive a withdrawn grant. Pages
    # without a stamp only have a connection identity, never a shared key.
    declined_pages: dict[str | int, int] = field(default_factory=dict)

    def declined(self, terminal: Terminal) -> bool:
        return self.declined_pages.get(terminal.pid or terminal.seq) == self.handover_gen

    def readers(self) -> list[Terminal]:
        return [t for t in self.terminals if t.role == ROLE_READONLY]

    def set_holder(self, terminal: Terminal) -> None:
        if self.holder is None:
            self.handover_gen += 1
        self.declined_pages.clear()
        self.holder = terminal

    def active(self) -> list[Terminal]:
        return [t for t in self.terminals if t.alive]

    def manager(self) -> Any:
        sessions = self.session_manager
        if sessions is None:
            return None
        try:
            return sessions[self.lanlan_name] if self.lanlan_name in sessions else None
        except Exception:
            return None


_rosters: dict[str, _Roster] = {}


def _roster(character_name: str) -> _Roster:
    roster = _rosters.get(character_name)
    if roster is None:
        roster = _Roster(lanlan_name=character_name)
        _rosters[character_name] = roster
    return roster


def _maybe_forget(roster: _Roster) -> None:
    if roster.terminals:
        return
    if roster.reservation is not None and roster.reservation.expires_at > time.monotonic():
        return
    _cancel_reservation(roster)
    if _rosters.get(roster.lanlan_name) is roster:
        del _rosters[roster.lanlan_name]


def reset_for_tests() -> None:
    for roster in list(_rosters.values()):
        _cancel_reservation(roster)
        _stop_cycle_timers(roster)
        for terminal in roster.terminals:
            # Detach the queue as well: a cancel alone can be lost, see _pump.
            # Not _stop_pump: a sync fixture calls this with no running loop.
            terminal.queue = None
            if terminal.pump is not None:
                terminal.pump.cancel()
    _rosters.clear()


# ---------------------------------------------------------------------------
# Outgoing frames
# ---------------------------------------------------------------------------


def _control_frame(event: str, **fields: Any) -> str:
    return json.dumps(WsEventType.TERMINAL_CONTROL.frame(event=event, **fields), ensure_ascii=False)


def _enqueue(terminal: Terminal, text: str) -> None:
    """Queue one frame for ``terminal``; its own pump task sends it in order."""
    if not terminal.alive:
        return
    if terminal.queue is None:
        terminal.queue = asyncio.Queue(maxsize=QUEUE_MAX)
        terminal.pump = _spawn(_pump(terminal))
    try:
        terminal.queue.put_nowait(text)
    except asyncio.QueueFull:
        if terminal.role == ROLE_READONLY:
            _kick(terminal, "queue full")
        elif terminal.role == ROLE_CONTROLLER:
            # Its own frames are rare control frames, but a page just promoted
            # may still hold its backlog of copies. A lost role or check frame
            # would leave the page out of step with the roster: close it, as
            # for a send timeout, and it comes back as the same page.
            logger.warning("[%s] controller terminal disconnected (queue full)", terminal.lanlan_name)
            terminal.closing = True
            _stop_pump(terminal)
            _spawn(_close_quietly(terminal.websocket))


def _send_control(terminal: Terminal | None, event: str, **fields: Any) -> None:
    if terminal is not None:
        _enqueue(terminal, _control_frame(event, **fields))


def _grant_action_scope(terminal: Terminal) -> None:
    # Page stamps are public routing data. Keep the confirmation scope on
    # the controlling connection only, rotating even on same-page handover.
    if not role_runtime_enabled():
        return
    scope = uuid.uuid4().hex
    terminal.websocket._neko_action_scope = scope
    _send_control(terminal, "action_scope", action_scope=scope)


def _end_action_scope(terminal: Terminal) -> None:
    if getattr(terminal.websocket, "_neko_action_scope", None):
        terminal.websocket._neko_action_scope = ""


async def _pump(terminal: Terminal) -> None:
    _in_pump.set(True)
    queue = terminal.queue
    # A send may finish just as depart() cancels wait_for. Even if that
    # successful send wins the race, never wait on a detached queue again.
    while queue is not None and terminal.queue is queue:
        text = await queue.get()
        if not terminal.alive:
            return
        if window.pin(terminal.websocket) is not None:
            roster = _rosters.get(terminal.lanlan_name)
            manager = roster.manager() if roster else None
            if not window.matches(terminal.websocket, terminal.lanlan_name, manager):
                _expire(terminal, manager)
                return
        try:
            await asyncio.wait_for(terminal.websocket.send_text(text), SEND_TIMEOUT_S)
            # A one-off grant needs no idle sender on a single window.
            if terminal.role == ROLE_CONTROLLER and queue.empty() and role_runtime_enabled():
                _drop_queue(terminal, queue)
                return
        except asyncio.TimeoutError:
            if terminal.role == ROLE_READONLY:
                _kick(terminal, "send timeout")
            else:
                # A control frame (check, role) is lost and the socket is not
                # getting through: close it. Its page reconnects as the same
                # page and takes its role back in step with the roster.
                logger.warning("[%s] controller terminal disconnected (send timeout)", terminal.lanlan_name)
                terminal.closing = True
                _drop_queue(terminal, queue)
                _spawn(_close_quietly(terminal.websocket))
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            # The socket is closing; the endpoint's finally removes it. A later
            # frame starts a fresh pump rather than piling up in this queue.
            _drop_queue(terminal, queue)
            return


def _drop_queue(terminal: Terminal, queue: asyncio.Queue) -> None:
    if terminal.queue is queue:
        terminal.queue = None
        terminal.pump = None


def _kick(terminal: Terminal, reason: str) -> None:
    """Disconnect a read-only terminal that cannot keep up, without dropping frames.

    Dropping a frame could lose a turn end or a character switch, so the
    terminal is closed instead; its frontend reconnects on its own and comes
    back read-only. Removal is synchronous so no further frame is queued.
    """
    if terminal.role != ROLE_READONLY:
        return
    roster = _rosters.get(terminal.lanlan_name)
    if not terminal.kicked_logged:
        terminal.kicked_logged = True
        logger.warning("[%s] read-only terminal disconnected (%s)", terminal.lanlan_name, reason)
    if roster is not None:
        _remove_reader(roster, terminal)
    terminal.role = ROLE_CLOSING
    _spawn(_close_quietly(terminal.websocket))


async def _close_quietly(websocket: Any, *, code: int = CLOSE_CODE_TRY_AGAIN) -> None:
    try:
        await asyncio.wait_for(websocket.close(code=code), CLOSE_TIMEOUT_S)
    except Exception:
        pass


def _stop_pump(terminal: Terminal) -> None:
    if terminal.pump is not None and terminal.pump is not asyncio.current_task():
        terminal.pump.cancel()
    terminal.pump = None
    terminal.queue = None


# ---------------------------------------------------------------------------
# Mirroring the controller's display traffic
# ---------------------------------------------------------------------------


def _is_mirrored_type(message_type: Any) -> bool:
    if not isinstance(message_type, str) or not message_type:
        return False
    return message_type not in UNMIRRORED_TYPES and not message_type.startswith(UNMIRRORED_TYPE_PREFIXES)


def _install_mirror(roster: _Roster, websocket: Any) -> None:
    """Hook the controller socket's low-level send so text frames can be copied.

    ``send_json`` and ``send_text`` both end in ``send`` on a real socket, so one
    hook covers every call site. The socket object itself is never replaced:
    many places compare ``manager.websocket is websocket``. Each frame re-checks
    that this socket is still the controller and that read-only terminals
    exist, so the hook can stay installed after a handover.
    """
    if getattr(websocket, "_neko_terminal_mirror", False):
        return
    character_name = roster.lanlan_name
    try:
        from starlette.websockets import WebSocket as _StarletteWebSocket
    except Exception:  # pragma: no cover - starlette is a hard dependency
        _StarletteWebSocket = None
    try:
        if _StarletteWebSocket is not None and isinstance(websocket, _StarletteWebSocket):
            original_send = websocket.send

            async def send(message):
                await original_send(message)
                if isinstance(message, dict) and message.get("type") == "websocket.send":
                    text = message.get("text")
                    if isinstance(text, str):
                        _mirror_text(character_name, websocket, text)

            websocket.send = send
        else:
            # Test doubles and other light sockets without the ASGI ``send``.
            original_text = getattr(websocket, "send_text", None)
            original_json = getattr(websocket, "send_json", None)
            if callable(original_text):
                async def send_text(data, *args, **kwargs):
                    result = await original_text(data, *args, **kwargs)
                    if isinstance(data, str):
                        _mirror_text(character_name, websocket, data)
                    return result

                websocket.send_text = send_text
            if callable(original_json):
                async def send_json(data, *args, **kwargs):
                    result = await original_json(data, *args, **kwargs)
                    if isinstance(data, dict):
                        _mirror_text(character_name, websocket, json.dumps(data, ensure_ascii=False))
                    return result

                websocket.send_json = send_json
        websocket._neko_terminal_mirror = True
    except Exception as exc:
        logger.warning("[%s] could not hook controller socket for read-only copies: %s", character_name, exc)


def _mirror_text(character_name: str, websocket: Any, text: str) -> None:
    if _in_pump.get():
        return  # a copy or control frame from this socket's own queue
    try:
        roster = _rosters.get(character_name)
        if roster is None or roster.holder is None or roster.holder.websocket is not websocket:
            return
        readers = roster.readers()
        if not readers:
            return
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        message_type = payload.get("type")
        if not _is_mirrored_type(message_type):
            return
        if message_type == "chat_blocks":
            request = payload.get("request_id")
            metadata = payload.get("metadata")
            if (isinstance(request, str) and request.startswith(("work-note:", "hobby:life:"))
                    and isinstance(metadata, dict) and metadata.get("source") == "system"):
                return  # A local bookmark or original is only for the requesting controller.
        if message_type == "nekopower_question":
            from main_logic.role_runtime import action_confirm

            if action_confirm.is_task_id(payload.get("task_id")):
                return  # A turn-local role decision belongs to the controller alone.
        if message_type == "catgirl_switched":
            _on_character_switch(roster, payload)
        elif message_type == "reload_page":
            _on_config_reload(roster)
        readers = roster.readers()
        if message_type.startswith(VISIT_TYPE_PREFIX) or _visit_write():
            # Visit frames go only to sockets that passed visit_bind (loopback,
            # Origin and CSRF), as the visit module itself sends them. That
            # includes what it writes under another type, such as the debrief
            # cards and previews sent as chat_blocks.
            readers = [reader for reader in readers if _visit_bound(reader.websocket)]
        for reader in readers:
            _enqueue(reader, text)
    except Exception as exc:
        logger.debug("[%s] read-only copy failed: %s", character_name, exc)


def _visit_write() -> bool:
    try:
        from main_routers.visit_router.display_socket import writing_bound_only
        return writing_bound_only()
    except Exception:
        return False


def _visit_bound(websocket: Any) -> bool:
    try:
        from main_routers.visit_router.display_socket import is_bound
        return is_bound(websocket)
    except Exception:
        return False


def _run_on_loop(roster: _Roster, callback: Callable[[], None]) -> None:
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None and (roster.loop is None or running is roster.loop):
        callback()
    elif roster.loop is not None and not roster.loop.is_closed():
        roster.loop.call_soon_threadsafe(callback)


def mirror_user_text(character_name: str, websocket: Any, text: str) -> None:
    """Show text typed on the controller on every read-only terminal.

    The backend never echoes typed text to the page (the page shows it
    itself), so the main copy path cannot see it; the router calls this when it
    accepts a typed ``stream_data`` from the controller.
    """
    roster = _rosters.get(character_name)
    if roster is None or roster.holder is None or roster.holder.websocket is not websocket:
        return
    if not roster.readers() or not isinstance(text, str) or not text.strip():
        return
    frame = json.dumps(WsEventType.USER_TRANSCRIPT.frame(text=text.strip()), ensure_ascii=False)
    for reader in roster.readers():
        _enqueue(reader, frame)


def mirror_emotion(character_name: str, emotion: Any, confidence: Any) -> None:
    """Copy an emotion result to read-only terminals.

    The controller gets its emotion over HTTP and applies it locally, so it
    never crosses the controller socket; ``emotion.py`` calls this where it
    queues the emotion. Read-only terminals skip their own emotion request.
    """
    try:
        roster = _rosters.get(character_name)
        if roster is None or not roster.readers():
            return
        frame = json.dumps(
            WsEventType.EMOTION.frame(emotion=emotion, confidence=confidence),
            ensure_ascii=False,
        )

        def deliver() -> None:
            for reader in roster.readers():
                _enqueue(reader, frame)

        _run_on_loop(roster, deliver)
    except Exception as exc:
        logger.debug("[%s] emotion copy failed: %s", character_name, exc)


# ---------------------------------------------------------------------------
# Admission and departure
# ---------------------------------------------------------------------------


def _reservation_valid(roster: _Roster) -> _Reservation | None:
    reservation = roster.reservation
    if reservation is not None and reservation.expires_at <= time.monotonic():
        # No longer binding, but a pending lapse still hands control to a
        # waiting read-only terminal: leave it to _reservation_lapsed.
        if roster.reservation_timer is None:
            _cancel_reservation(roster)
        return None
    return reservation


def _cancel_reservation(roster: _Roster) -> None:
    roster.reservation = None
    if roster.reservation_timer is not None:
        roster.reservation_timer.cancel()
        roster.reservation_timer = None


def _set_reservation(roster: _Roster, kind: str, value: str, *, strict: bool) -> None:
    current = _reservation_valid(roster)
    if current is not None and current.strict and not strict and current.kind == kind and current.value == value:
        return  # keep the stronger reservation already recorded for this terminal
    if roster.reservation_timer is not None:
        roster.reservation_timer.cancel()
        roster.reservation_timer = None
    roster.reservation = _Reservation(kind, value, time.monotonic() + RESERVATION_S, strict)
    _ensure_reservation_timer(roster)


def _ensure_reservation_timer(roster: _Roster) -> None:
    """Hand control to the earliest read-only terminal when a reservation lapses.

    Only needed while read-only terminals are waiting; a lone reconnect is
    judged against ``expires_at`` at admission time instead.
    """
    reservation = roster.reservation
    if reservation is None or roster.reservation_timer is not None or not roster.readers():
        return
    loop = roster.loop
    if loop is None:
        return
    delay = max(0.0, reservation.expires_at - time.monotonic())
    roster.reservation_timer = loop.call_later(delay, lambda: _spawn(_reservation_lapsed(roster, reservation)))


async def _reservation_lapsed(roster: _Roster, reservation: _Reservation) -> None:
    if roster.reservation is not reservation:
        return
    roster.reservation_timer = None
    roster.reservation = None
    if roster.holder is not None:
        return
    readers = roster.readers()
    if not readers:
        _maybe_forget(roster)
        return
    # Pages about to reload are skipped; they come back as new connections.
    manager = roster.manager()
    readers = [t for t in readers if not _reload_stale(roster, t, manager)]
    if not readers:
        # Only pages about to reload are here: keep the reservation for one
        # more period, or every page would come back read-only with no one
        # holding control (the reserved page may be slow to reload).
        if reservation.extensions < RESERVATION_EXTENSIONS_MAX:
            roster.reservation = _Reservation(reservation.kind, reservation.value,
                                              time.monotonic() + RESERVATION_S, reservation.strict,
                                              reservation.extensions + 1)
            _ensure_reservation_timer(roster)
        return
    # No socket is promised a grant before the manager lock. Only a strict
    # tab or character reservation still has priority over the live queue.
    await _recover_vacancy(roster, roster.handover_gen, priority=reservation)


def _reload_stale(roster: _Roster, terminal: Terminal, manager: Any) -> bool:
    """``terminal`` connected before reload_page went out and is about to reload."""
    return terminal.seq <= roster.reload_seq and getattr(manager, "_reload_pending", False) is True


def _remember_tid(roster: _Roster, tid: str) -> None:
    if not tid:
        return
    if tid in roster.seen_tids:
        roster.seen_tids.remove(tid)
    roster.seen_tids.append(tid)
    del roster.seen_tids[:-_SEEN_TIDS_MAX]


def _expire(terminal: Terminal, manager: Any) -> None:
    """Detach now. An expelled page cannot reconnect to claim its old role."""
    roster = _rosters.get(terminal.lanlan_name)
    held_control = roster is not None and roster.holder is terminal
    depart(terminal, reserve_reconnect=False)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return  # Synchronous admission has no transport or sender.
    _spawn(_close_quietly(terminal.websocket, code=window.CHANGED))
    if held_control and manager is not None and roster.readers():
        # Recover this vacancy, not a grant to a page that may leave before
        # the replacement manager is ready. No reconnect timer for an eviction.
        terminal.expiry_recovery = _spawn(_recover_vacancy(roster, roster.handover_gen))


def _queue_uid(roster: _Roster, manager: Any) -> str | None:
    # A retained manager can still have the old card after the registry
    # loses a unique UID. Ordinary pages then follow the name as before.
    if getattr(manager, "_window_registry_uid", "") is None:
        return None
    return window.unique_uid(getattr(manager, "character_basic_config", None), roster.lanlan_name)


def _current_request(roster: _Roster, manager: Any, terminal: Terminal) -> bool:
    # A live ordinary page can follow a name. Transferring another connection's
    # queue place also requires the original character, when its UID is known.
    if terminal not in roster.waiting or terminal.queue_origin is None:
        return True
    original, uid = terminal.queue_origin
    return original == terminal.session_uuid or window.owns_uid(manager, roster.lanlan_name, uid)


def _prune_stale_requests(roster: _Roster, manager: Any) -> None:
    for terminal in tuple(roster.waiting):
        if not _current_request(roster, manager, terminal):
            terminal.awaiting_profile = True
            _cancel_request(roster, terminal, withdrawn=False)

    # Registry updates can precede publication of the replacement manager.
    # Dropping an inherited priority must not re-grant it on the old profile.
    pending = [t for t in roster.readers() if t.awaiting_profile]
    if pending:
        uid = _queue_uid(roster, manager)
        if uid is None or window.owns_uid(manager, roster.lanlan_name, uid):
            for terminal in pending:
                terminal.awaiting_profile = False
            # Only resume a check that already missed this publication.
            # An in-flight recovery will see the new readers under the lock.
            missed, roster.profile_vacancy_gen = roster.profile_vacancy_gen, None
            if manager is not None and missed == roster.handover_gen:
                _run_on_loop(roster, lambda: _spawn(_recover_vacancy(roster, missed)))


def _eligible_reader(roster: _Roster, manager: Any, candidates: Iterable[Terminal]) -> Terminal | None:
    return next((t for t in candidates if t.role == ROLE_READONLY and not t.closing
                 and not roster.declined(t) and not t.awaiting_profile
                 and not _reload_stale(roster, t, manager)
                 and window.matches(t.websocket, roster.lanlan_name, manager)), None)


def _vacancy_reader(roster: _Roster, manager: Any, priority: _Reservation | None) -> Terminal | None:
    # The previous reader may have left, reconnected or lost its character
    # while the switch waited. Retire invalid fixed pages before selecting.
    expire_mismatched_windows(roster.lanlan_name, manager)
    preferred = (t for t in roster.terminals if priority is not None and priority.strict and priority.matches(t))
    return _eligible_reader(roster, manager, itertools.chain(preferred, roster.waiting, roster.terminals))


async def _recover_vacancy(
    roster: _Roster, generation: int, *, priority: _Reservation | None = None, reservation: _Reservation | None = None,
) -> None:
    # Cleanup and expiry share one handoff. If expiry overtakes a slow
    # cleanup, the old reservation no longer matches and only expiry may win.
    while (_rosters.get(roster.lanlan_name) is roster and roster.handover_gen == generation
           and roster.holder is None and roster.reservation is reservation):
        if roster.switching is None:
            await _switch(roster, None, old=None, priority=priority or reservation)
            return
        await roster.switching.wait()


def expire_mismatched_windows(name: str, manager: Any) -> bool:
    """Return whether an admission may take a newly vacated controller slot."""
    roster = _rosters.get(name)
    holder = roster.holder if roster else None
    if roster is not None:
        for terminal in roster.active():
            if not window.matches(terminal.websocket, name, manager):
                _expire(terminal, manager)
        _prune_stale_requests(roster, manager)
    return holder is not None and holder.role == ROLE_GONE


def _bind_profile_expiry(terminal: Terminal) -> None:
    """Let a profile read expel its own page without retaining the terminal."""
    registered = weakref.ref(terminal)

    def expire(owner: Any) -> bool:
        page = registered()
        if page is None or page.role == ROLE_GONE:
            return True
        roster = _rosters.get(page.lanlan_name)
        if roster is None or page not in roster.terminals:
            return False
        if roster.manager() is not owner:
            # A rebuild may have transferred this socket to its successor.
            return True
        expire_mismatched_windows(page.lanlan_name, owner)
        return page.role == ROLE_GONE

    terminal.websocket._neko_expire_profile = expire


def admit(
    character_name: str,
    websocket: Any,
    session_uuid: uuid.UUID,
    *,
    session_id_map: Any,
    session_manager: Any,
    on_demoted: Callable[[], Awaitable[None]] | None = None,
    on_promoted: Callable[[], Awaitable[None]] | None = None,
) -> Terminal:
    """Register a new connection and decide whether it controls input.

    Synchronous on purpose: the router calls it between its own synchronous
    ``session_id`` bookkeeping, so no other connection can interleave.
    """
    manager = session_manager.get(character_name)
    expired_holder = expire_mismatched_windows(character_name, manager)
    roster = _roster(character_name)
    roster.session_id_map = session_id_map
    roster.session_manager = session_manager
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    else:
        roster.loop = loop
    tid, pid = read_identity(websocket)
    terminal = Terminal(character_name, websocket, session_uuid, tid, pid, ROLE_READONLY, next(_connect_seq),
                        on_demoted=on_demoted, on_promoted=on_promoted)
    active = roster.active()
    holder = roster.holder
    reservation = _reservation_valid(roster)
    new_tid = ""
    replaced_reader: Terminal | None = None
    takeover_from: Terminal | None = None

    if not active:
        if reservation is None or (reservation.matches(terminal) and not roster.declined(terminal)):
            terminal.role = ROLE_CONTROLLER
        elif not reservation.strict and not roster.declined(terminal) and not (tid and tid in roster.seen_tids):
            # A terminal never seen here, with nothing else connected: this is
            # the single-terminal case (e.g. a new tab right after closing one).
            terminal.role = ROLE_CONTROLLER
    elif holder is not None and pid and pid == holder.pid:
        terminal.role = ROLE_CONTROLLER
        takeover_from = holder
    elif holder is not None and tid and tid == holder.tid:
        displacer = roster.displaced.get(pid) if pid else None
        if displacer is holder and holder.alive:
            # The page this holder displaced came back while the holder lives:
            # a duplicated tab (sessionStorage is copied with the tab).
            new_tid = str(uuid.uuid4())
            terminal.tid = new_tid
        else:
            terminal.role = ROLE_CONTROLLER
            takeover_from = holder
            if holder.pid:
                roster.displaced[holder.pid] = terminal
    elif pid and any(t.role == ROLE_READONLY and t.pid == pid for t in active):
        replaced_reader = next(t for t in active if t.role == ROLE_READONLY and t.pid == pid)
    elif tid and any(t.role == ROLE_READONLY and t.tid == tid for t in active):
        # A copy of a read-only tab (sessionStorage is copied with the tab):
        # give it its own identity, or once one of the two pages holds control
        # a refresh of the other would look like that terminal reloading.
        new_tid = str(uuid.uuid4())
        terminal.tid = new_tid
    elif holder is None and reservation is not None and reservation.matches(terminal) and not roster.declined(terminal):
        terminal.role = ROLE_CONTROLLER

    # Resolve duplicates first: a new tab may have copied a reader's tid.
    # A lapse awaiting its timer and a reader already eligible for the slot
    # both take precedence. On eviction during this admission, keep queue priority.
    if (holder is None and roster.reservation is None and replaced_reader is None
            and not roster.declined(terminal)
            and _eligible_reader(roster, manager, roster.waiting if expired_holder else active) is None):
        terminal.role = ROLE_CONTROLLER

    roster.terminals.append(terminal)
    if window.pin(websocket) is not None:
        _bind_profile_expiry(terminal)
    _remember_tid(roster, terminal.tid)

    if replaced_reader is not None:
        terminal.awaiting_profile = replaced_reader.awaiting_profile
        replaced_reader.role = ROLE_SUPERSEDED
        replaced_reader.left_as_reader = True
        _stop_pump(replaced_reader)
        if replaced_reader in roster.terminals:
            roster.terminals.remove(replaced_reader)
        if replaced_reader in roster.waiting:
            terminal.queue_origin = replaced_reader.queue_origin
            roster.waiting[roster.waiting.index(replaced_reader)] = terminal

    if terminal.role == ROLE_CONTROLLER:
        if takeover_from is not None:
            _end_action_scope(takeover_from)
            takeover_from.role = ROLE_SUPERSEDED
            _stop_pump(takeover_from)
            if takeover_from in roster.terminals:
                roster.terminals.remove(takeover_from)
        if roster.opening_waits_text and (not terminal.pid or roster.opening_pid != terminal.pid):
            # Another page left a send unfinished: its text never comes from
            # this one. The same page reconnecting keeps it; a connection
            # without a pid cannot be told apart, so it does not.
            _clear_opening(roster)
        roster.set_holder(terminal)
        _cancel_reservation(roster)

    # Synchronous hosts can register ownership without a live transport.
    # Only a connection on a running loop can receive a grant or start a pump.
    if loop is None:
        return terminal

    if terminal.role == ROLE_CONTROLLER:
        if new_tid:
            _send_control(terminal, "role", role=ROLE_CONTROLLER, tid=new_tid)
        _grant_action_scope(terminal)
        if roster.readers():
            _install_mirror(roster, websocket)
        if takeover_from is not None and (roster.check is not None or roster.approved):
            # Same terminal reconnected mid-handover: ask the new socket again.
            _restart_cycle_for_new_socket(roster)
    else:
        if holder is not None:
            _install_mirror(roster, holder.websocket)
        fields = {"role": ROLE_READONLY}
        if new_tid:
            fields["tid"] = new_tid
        _send_control(terminal, "role", **fields)
        if replaced_reader is not None:
            _prune_stale_requests(roster, manager)
        if terminal in roster.waiting:
            # The same page reconnected while queued: its frontend cleared the
            # queue card with the old socket, so show where it stands again.
            _send_control(terminal, "queue", state=_queue_state(roster))
        _ensure_reservation_timer(roster)
        if holder is not None:
            _resync_focus_soon(roster)
    return terminal


def _resync_focus_soon(roster: _Roster) -> None:
    """Re-send the current focus glow for a read-only page that just joined.

    A single window gets it from ``greeting_check``, which a read-only page's
    socket may not send; later changes already reach it through the copy hook.
    The manager re-sends on the controller's socket, so the frames reach every
    read-only page the same way (the controller sees its current state again).
    """
    manager = roster.manager()
    resync = getattr(manager, "resync_focus_for_new_window", None)
    if not callable(resync):
        return

    async def run() -> None:
        try:
            await resync()
        except Exception:
            logger.debug("[%s] focus resync for a read-only terminal failed", roster.lanlan_name, exc_info=True)

    try:
        _spawn(run())
    except RuntimeError:
        pass  # no running loop (synchronous caller): nothing to re-send on


@dataclass(eq=False)
class Departure:
    terminal: Terminal
    was_readonly: bool
    grant_to: Terminal | None = None
    reservation: _Reservation | None = None


def depart(terminal: Terminal | None, *, reserve_reconnect: bool = True) -> Departure | None:
    """Remove a closing connection. Synchronous: call before any ``await``."""
    if terminal is None:
        return None
    was_role = terminal.role
    if was_role in (ROLE_READONLY, ROLE_CLOSING):
        terminal.left_as_reader = True
    departure = Departure(terminal, was_readonly=terminal.left_as_reader)
    if was_role == ROLE_GONE:
        # Expiry already detached this socket. The endpoint still needs its
        # original role in finally, without replaying cleanup or a grant.
        return departure
    roster = _rosters.get(terminal.lanlan_name)
    _end_action_scope(terminal)
    if roster is None:
        terminal.role = ROLE_GONE
        return departure
    if was_role in (ROLE_READONLY, ROLE_CLOSING):
        _remove_reader(roster, terminal)
        _maybe_forget(roster)
        return departure
    terminal.role = ROLE_GONE
    _stop_pump(terminal)
    if terminal in roster.terminals:
        roster.terminals.remove(terminal)
    for pid, displacer in list(roster.displaced.items()):
        if displacer is terminal:
            del roster.displaced[pid]
    if was_role == ROLE_CONTROLLER and roster.holder is terminal:
        roster.holder = None
        _stop_cycle_timers(roster)
        roster.check = None
        roster.approved = False
        roster.take_now = False
        waiting = [t for t in roster.waiting if t.role == ROLE_READONLY]
        if not reserve_reconnect:
            _clear_opening(roster)
            if roster.reservation is not None and roster.reservation.matches(terminal):
                _cancel_reservation(roster)
        elif waiting:
            departure.grant_to = waiting[0]
            # finish_departure hands control over once the router's cleanup is
            # done. Should that cleanup fail or be cancelled first, this
            # reservation's timer hands it over instead.
            _set_reservation(roster, "tid", waiting[0].tid, strict=False)
            departure.reservation = roster.reservation
        else:
            roster.waiting.clear()
            _set_reservation(roster, "tid", terminal.tid, strict=False)
    _maybe_forget(roster)
    return departure


async def finish_departure(departure: Departure | None) -> None:
    """Run after the router's own disconnect cleanup has finished."""
    if departure is None or departure.grant_to is None:
        return
    roster = _rosters.get(departure.terminal.lanlan_name)
    if roster is None or roster.reservation is not departure.reservation:
        return
    recovery = _recover_vacancy(roster, roster.handover_gen, reservation=departure.reservation)
    if roster.switching is not None:
        _spawn(recovery)  # The previous switch may itself be waiting on disconnect.
    else:
        await recovery


def _remove_reader(roster: _Roster, terminal: Terminal) -> None:
    terminal.role = ROLE_GONE
    _stop_pump(terminal)
    if terminal in roster.terminals:
        roster.terminals.remove(terminal)
    if terminal in roster.waiting:
        roster.waiting.remove(terminal)
        # Once the holder has gone, the check is already over. Removing a
        # queued reader must not cancel recovery for the remaining readers.
        if not roster.waiting and roster.holder is not None:
            _end_cycle(roster, notify_holder=True)
    if not roster.readers() and roster.reservation_timer is not None:
        roster.reservation_timer.cancel()
        roster.reservation_timer = None


# ---------------------------------------------------------------------------
# Queries used by the router
# ---------------------------------------------------------------------------


def is_readonly(terminal: Terminal | None) -> bool:
    return terminal is not None and terminal.role in (ROLE_READONLY, ROLE_CLOSING)


def current_viewing_controller(manager: Any) -> Terminal | None:
    """Only the live controller can invite a separate subtitle observer."""
    roster = _rosters.get(manager.lanlan_name)
    if roster is None or roster.manager() is not manager:
        return None
    holder = roster.holder
    if (holder is not None and not holder.closing and holder.role == ROLE_CONTROLLER and not input_blocked(holder)
            and holder.websocket is manager.websocket):
        return holder
    return None


def input_blocked(terminal: Terminal | None, message: dict | None = None) -> bool:
    """True while the controller is handing over: no new turn may start.

    The text of a send that opened with start_session before the handover
    began is part of that send, not a new turn, so it is let through.
    """
    if terminal is None or terminal.role != ROLE_CONTROLLER:
        return False
    roster = _rosters.get(terminal.lanlan_name)
    if roster is None or roster.holder is not terminal or not roster.approved:
        return False
    if (message is not None and message.get("action") == "stream_data"
            and message.get("input_type") in (_TEXT_INPUT_TYPES | _ATTACHMENT_INPUT_TYPES)
            and _opening(roster, roster.manager())):
        return False
    return True


def _opening(roster: _Roster, manager: Any) -> bool:
    """A typed send opened with start_session and its text has not arrived yet.

    Its attachments and text are still let through: within TEXT_OPENING_S, or
    for as long as the session is still starting (a slow start).
    """
    if not roster.opening_waits_text:
        return False
    if time.monotonic() < roster.opening_until:
        return True
    return getattr(manager, "is_starting", False) is True


def note_input(terminal: Terminal | None, message: dict) -> None:
    """Record a typed send the controller has begun (accepted input only)."""
    if terminal is None or terminal.role != ROLE_CONTROLLER:
        return
    roster = _rosters.get(terminal.lanlan_name)
    if roster is None or roster.holder is not terminal:
        return
    action = message.get("action")
    input_type = message.get("input_type")
    now = time.monotonic()
    if _is_live_share_frame(message):
        # A continuous screen / camera share frame is not part of any send.
        return
    if action == "avatar_interaction":
        # Its reply starts from a background task: not idle until it begins.
        # Like an image, it does not bring back a typed opening that expired.
        if not _opening(roster, roster.manager()):
            roster.opening_waits_text = False
        roster.opening_until = max(roster.opening_until, now + REPLY_START_GRACE_S)
    elif action == "start_session":
        if input_type in _TEXT_INPUT_TYPES:
            roster.opening_waits_text = True
            roster.opening_until = now + TEXT_OPENING_S
            roster.opening_pid = terminal.pid
    elif action == "stream_data":
        if input_type == "text":
            roster.opening_waits_text = False
            roster.opening_until = now + REPLY_START_GRACE_S
        elif input_type in _ATTACHMENT_INPUT_TYPES:
            if _opening(roster, roster.manager()):
                # An attachment of the send still opening: its text may follow.
                roster.opening_until = max(roster.opening_until, now + REPLY_START_GRACE_S)
            elif input_type in _TEXT_INPUT_TYPES:
                # An image sent into a running session: its reply is about to
                # start. An expired opening is not brought back by it, and a
                # lone screen / camera frame (screen sharing) is not a send.
                roster.opening_waits_text = False
                roster.opening_until = max(roster.opening_until, now + REPLY_START_GRACE_S)


def _clear_opening(roster: _Roster) -> None:
    roster.opening_until = 0.0
    roster.opening_waits_text = False
    roster.opening_pid = ""


def readonly_count(character_name: str) -> int:
    roster = _rosters.get(character_name)
    return len(roster.readers()) if roster is not None else 0


# ---------------------------------------------------------------------------
# Character switch / config reload seen on the controller socket
# ---------------------------------------------------------------------------


def _on_character_switch(roster: _Roster, payload: dict) -> None:
    holder = roster.holder
    _end_cycle(roster, notify_holder=True)
    roster.waiting.clear()
    new_name = payload.get("new_catgirl")
    if holder is None or not isinstance(new_name, str) or not new_name or not holder.pid:
        return
    target = _roster(new_name)
    if target.loop is None:
        target.loop = roster.loop
    if target.holder is None:
        # The switching page now owns the vacancy. Even if this reservation
        # also lapses during a lock wait, the previous grant cannot resume.
        target.handover_gen += 1
    _set_reservation(target, "pid", holder.pid, strict=True)


def _on_config_reload(roster: _Roster) -> None:
    holder = roster.holder
    # Every socket connected so far is about to reload (see _request).
    roster.reload_seq = next(_connect_seq)
    _end_cycle(roster, notify_holder=True)
    roster.waiting.clear()
    if holder is not None and holder.tid:
        _set_reservation(roster, "tid", holder.tid, strict=True)


# ---------------------------------------------------------------------------
# Handover: queue, pre-handover check, "finished talking", switch
# ---------------------------------------------------------------------------


def _stop_cycle_timers(roster: _Roster) -> None:
    if roster.check is not None and roster.check.timer is not None:
        roster.check.timer.cancel()
        roster.check.timer = None
    if roster.poll_task is not None and roster.poll_task is not asyncio.current_task():
        roster.poll_task.cancel()
    roster.poll_task = None


def _end_cycle(roster: _Roster, *, notify_holder: bool) -> None:
    """Abandon the current handover attempt; the waiting list is left to the caller."""
    check = roster.check
    approved = roster.approved
    roster.handover_gen += 1
    _stop_cycle_timers(roster)
    roster.check = None
    roster.approved = False
    roster.take_now = False
    if notify_holder and roster.holder is not None:
        if check is not None:
            _send_control(roster.holder, "check_cancel", check_id=check.check_id)
        if approved:
            _send_control(roster.holder, "handover_cleared")


def _deny_all(roster: _Roster, reason: str) -> None:
    waiting = list(roster.waiting)
    roster.waiting.clear()
    _end_cycle(roster, notify_holder=True)
    for terminal in waiting:
        _send_control(terminal, "denied", reason=reason)


def _restart_cycle_for_new_socket(roster: _Roster) -> None:
    # The handover in progress was for the old socket: let it give up, so it
    # cannot deny the check now asked of the new one.
    roster.handover_gen += 1
    _stop_cycle_timers(roster)
    roster.check = None
    roster.approved = False
    if roster.waiting:
        _start_check(roster, "request")


def _is_unpatched_helper(fn: Any, expected_module: str, expected_qualname: str) -> bool:
    """Return True when ``fn`` is still the unpatched legacy helper from ``expected_module``."""
    return (
        callable(fn)
        and getattr(fn, "__module__", "") == expected_module
        and getattr(fn, "__qualname__", "") == expected_qualname
        and not hasattr(fn, "__wrapped__")
    )


def _backend_busy_reason(roster: _Roster) -> str | None:
    from utils.takeover_lease import TakeoverKind, get_takeover_lease_registry

    name = roster.lanlan_name
    registry = get_takeover_lease_registry()
    try:
        from utils.theater_activity import is_theater_active
        if _is_unpatched_helper(is_theater_active, "utils.theater_activity", "is_theater_active"):
            theater_busy = registry.is_theater_active(name)
        else:
            theater_busy = bool(is_theater_active(name))
        if theater_busy:
            return "theater"
    except Exception:
        logger.debug("[%s] theater check failed", name, exc_info=True)
    try:
        from utils.game_route_state import is_game_route_active
        if _is_unpatched_helper(is_game_route_active, "utils.game_route_state", "is_game_route_active"):
            game_busy = registry.is_active(name, kind=TakeoverKind.GAME)
        else:
            game_busy = bool(is_game_route_active(name))
        if game_busy:
            return "game"
    except Exception:
        logger.debug("[%s] game route check failed", name, exc_info=True)
    try:
        # The visit transport stays with the page that started it; control
        # moving away would split the visit's input from its sound and picture.
        from utils.visit_route_state import is_visit_route_active
        if _is_unpatched_helper(is_visit_route_active, "utils.visit_route_state", "is_visit_route_active"):
            visit_lease = registry.get_exclusive_lease(name, kind=TakeoverKind.VISIT)
            visit_busy = visit_lease is not None and visit_lease.is_locked
        else:
            visit_busy = bool(is_visit_route_active(name))
        if visit_busy:
            return "visit"
    except Exception:
        logger.debug("[%s] visit route check failed", name, exc_info=True)
    return None


def _holder_idle(roster: _Roster) -> bool:
    """The controller finished its turn: the three proactive-release conditions.

    No reply in progress, no voice playing (reported by the controller's
    ``voice_play_start/end``), and the proactive state machine idle. Read only.
    A typed send still opening (see TEXT_OPENING_S) also counts as a turn.
    """
    manager = roster.manager()
    if time.monotonic() < roster.opening_until or _opening(roster, manager):
        return False
    if manager is None:
        return True
    if getattr(manager, "is_starting", False) is True:
        # A session still starting (typed or voice): it binds the controller's
        # socket once it is up, so it has to finish before the handover.
        return False
    try:
        is_voice_playing = getattr(manager, "_is_voice_playing", None)
        if callable(is_voice_playing) and is_voice_playing():
            return False
    except Exception:
        pass
    try:
        state = manager.state
        phase = getattr(state.phase, "name", "IDLE")
        # A round still preparing that was cancelled says nothing more (see
        # _cancel_proactive_preparation): not worth waiting for.
        if phase != "IDLE" and not (phase == "PHASE1" and _proactive_cancelled(state)):
            return False
    except Exception:
        pass
    try:
        from main_logic.session_state import session_reply_in_progress
        if session_reply_in_progress(getattr(manager, "session", None)):
            return False
    except Exception:
        pass
    return True


def _proactive_cancelled(state: Any) -> bool:
    is_preempted = getattr(state, "is_proactive_preempted", None)
    return callable(is_preempted) and is_preempted() is True


def _cancel_proactive_preparation(roster: _Roster) -> None:
    """Cancel a proactive round that is still preparing, as typed input would.

    Only while someone waits for control. A round in PHASE1 is still
    fetching and thinking and has said nothing yet, which can take a minute;
    a user's input cancels it at its next checkpoint, so a handover does too
    instead of waiting for it to speak. Once it speaks (PHASE2 on) the
    handover waits as before. Uses the state machine's own flag, as input does.

    The round stays cancelled if the request is later withdrawn or the final
    check refuses: like a typed message, it is not started again, and the
    next proactive round comes on the usual schedule.
    """
    manager = roster.manager()
    try:
        state = manager.state
        if getattr(state.phase, "name", "") != "PHASE1" or _proactive_cancelled(state):
            return
        state.mark_user_input_preempt()
        logger.info("[%s] proactive round still preparing cancelled for a handover", roster.lanlan_name)
    except Exception as exc:
        logger.debug("[%s] cancelling a preparing proactive round failed: %s", roster.lanlan_name, exc)


def _start_check(roster: _Roster, phase: str) -> None:
    holder = roster.holder
    if holder is None:
        return
    roster.check_seq += 1
    check = _Check(roster.check_seq, phase)
    roster.check = check
    _send_control(holder, "check", check_id=check.check_id, phase=phase)
    if roster.confirming_holder is holder:
        # Still asking its user from an earlier check (the requester gave up
        # and asked again): wait for the answer, as for that check.
        check.state = "confirming"
        for terminal in roster.waiting:
            _send_control(terminal, "queue", state="confirming")
        return
    if roster.loop is not None:
        check.timer = roster.loop.call_later(
            CHECK_REPLY_TIMEOUT_S, lambda: _spawn(_check_timed_out(roster, check)),
        )


async def _check_timed_out(roster: _Roster, check: _Check) -> None:
    # Only guards a frontend that never answers; once it said "confirming"
    # the user is being asked and there is no time limit.
    if roster.check is check and check.state == "asking":
        logger.info("[%s] controller did not answer the handover check; treating it as ok", roster.lanlan_name)
        await _apply_check_answer(roster, check, "ok")


async def handle_control(terminal: Terminal | None, message: dict) -> None:
    if terminal is None:
        return
    roster = _rosters.get(terminal.lanlan_name)
    if roster is None:
        return
    op = message.get("op")
    if op == "sync":
        # A page that was locked before reconnecting asks for its role: the new
        # connection may be the controller without any frame (it is the only
        # terminal left). Only a page that has been read-only sends this.
        # ``initial``: a desktop chat window that opened after its pet window's
        # role frame asks too; only a read-only connection needs an answer,
        # or a controller already handing over (the window missed
        # handover_pending and would type into a turn that is dropped).
        if message.get("initial") is True and terminal.role != ROLE_READONLY:
            if terminal is roster.holder and roster.approved:
                _send_control(terminal, "handover_pending")
            return
        if terminal.role in (ROLE_CONTROLLER, ROLE_READONLY):
            _send_control(terminal, "role", role=terminal.role)
        return
    if terminal.role == ROLE_READONLY:
        if op in ("request", "take_now"):
            await _request(roster, terminal, take_now=(op == "take_now"))
        elif op == "cancel":
            _cancel_request(roster, terminal)
    elif terminal.role == ROLE_CONTROLLER and roster.holder is terminal and op == "check_reply":
        # Any answer, even to a check already given up, shows the page is
        # no longer held by a dialog.
        if roster.confirming_holder is terminal:
            roster.confirming_holder = None
        check = roster.check
        if check is None or message.get("check_id") != check.check_id:
            return
        answer = message.get("answer")
        if answer in ("ok", "busy", "confirming", "declined"):
            await _apply_check_answer(roster, check, answer)


async def _request(roster: _Roster, terminal: Terminal, *, take_now: bool) -> None:
    manager = roster.manager()
    _prune_stale_requests(roster, manager)
    if terminal.awaiting_profile or _reload_stale(roster, terminal, manager):
        # reload_page went out and every page is about to reload (the
        # frontend waits ~2.5s): this socket connected before it, so it is
        # one of the dying ones, and binding it would undo the reload guard.
        # Pages that reconnected since are asked as usual.
        logger.info("[%s] control request ignored: the page is reloading", roster.lanlan_name)
        return
    if roster.holder is None:
        reservation = _reservation_valid(roster)
        queued = _eligible_reader(roster, roster.manager(), roster.waiting)
        if ((queued is not None and queued is not terminal)
                or (reservation is not None and not reservation.matches(terminal)
                    and any(reservation.matches(t) for t in roster.readers()))):
            # Control is kept for the terminal that was queued when the
            # controller left; it gets control once the disconnect is handled.
            _send_control(terminal, "denied", reason="another_request")
            return
        if not await _switch(roster, terminal, old=None) and terminal.role == ROLE_READONLY:
            _send_control(terminal, "denied", reason="another_request")
        return
    if roster.waiting and terminal not in roster.waiting:
        # One request at a time (user 2026-12-01): another terminal is already
        # asking, so this one must ask again once that request is settled.
        _send_control(terminal, "denied", reason="another_request")
        return
    reason = _backend_busy_reason(roster)
    if reason is not None:
        if terminal in roster.waiting:
            roster.waiting.clear()
            _end_cycle(roster, notify_holder=True)
        _send_control(terminal, "denied", reason=reason)
        return
    if terminal in roster.waiting:
        # Asking again: re-show the state, or turn the request into take-now.
        if take_now and not roster.take_now:
            roster.take_now = True
            if roster.approved and roster.check is None:
                await _final_phase(roster)
                return
        _send_control(terminal, "queue", state=_queue_state(roster))
        return
    uid = _queue_uid(roster, manager)
    terminal.queue_origin = (terminal.session_uuid, uid) if uid else None
    roster.waiting.append(terminal)
    roster.take_now = take_now
    roster.cycle_started = time.monotonic()
    _send_control(terminal, "queue", state="queued")
    _start_check(roster, "request")


def _queue_state(roster: _Roster) -> str:
    return "confirming" if roster.check is not None and roster.check.state == "confirming" else "queued"


def _cancel_request(roster: _Roster, terminal: Terminal, *, withdrawn: bool = True) -> None:
    queued = terminal in roster.waiting
    if roster.holder is None:
        if queued and not withdrawn:
            terminal.withdrawable_gen = roster.handover_gen
        elif withdrawn and (queued or terminal.withdrawable_gen == roster.handover_gen):
            # Keep the cleanup barrier and timer for the other readers.
            roster.declined_pages[terminal.pid or terminal.seq] = roster.handover_gen
    if not queued:
        return
    roster.waiting.remove(terminal)
    terminal.queue_origin = None
    # Said back on the connection: a desktop pet window shares it with the
    # chat window whose card was cancelled, and is still queued otherwise.
    _send_control(terminal, "queue", state="cancelled")
    if not roster.waiting and roster.holder is not None:
        _end_cycle(roster, notify_holder=True)


async def _apply_check_answer(roster: _Roster, check: _Check, answer: str) -> None:
    if roster.check is not check:
        return
    if answer == "confirming":
        if check.timer is not None:
            check.timer.cancel()
            check.timer = None
        check.state = "confirming"
        roster.confirming_holder = roster.holder
        for terminal in roster.waiting:
            _send_control(terminal, "queue", state="confirming")
        return
    if answer in ("busy", "declined"):
        # The controller answered this check itself: no check_cancel back to it.
        if check.timer is not None:
            check.timer.cancel()
        roster.check = None
        _deny_all(roster, answer)
        return
    # ok
    if check.timer is not None:
        check.timer.cancel()
    roster.check = None
    if not roster.waiting:
        _end_cycle(roster, notify_holder=True)
        return
    if check.phase == "request":
        roster.approved = True
        _send_control(roster.holder, "handover_pending")
        if check.state == "confirming":
            for terminal in roster.waiting:
                _send_control(terminal, "queue", state="queued")
        if roster.take_now:
            await _final_phase(roster)
            return
        _ensure_poll(roster)
        await _maybe_hand_over(roster)
        return
    await _switch(roster, roster.waiting[0], old=roster.holder)


def _ensure_poll(roster: _Roster) -> None:
    if roster.poll_task is None or roster.poll_task.done():
        roster.poll_task = _spawn(_poll_idle(roster))


async def _poll_idle(roster: _Roster) -> None:
    try:
        while roster.approved and roster.waiting and roster.holder is not None:
            await asyncio.sleep(IDLE_POLL_S)
            await _maybe_hand_over(roster)
    except asyncio.CancelledError:
        pass
    finally:
        if roster.poll_task is asyncio.current_task():
            roster.poll_task = None


async def _maybe_hand_over(roster: _Roster) -> None:
    if not roster.approved or roster.check is not None or not roster.waiting or roster.switching:
        return
    _cancel_proactive_preparation(roster)
    if _holder_idle(roster) or time.monotonic() - roster.cycle_started >= HANDOVER_CAP_S:
        await _final_phase(roster)


async def _final_phase(roster: _Roster) -> None:
    """Second check, right before switching: the controller tidies its windows."""
    if roster.check is not None or not roster.waiting or roster.holder is None:
        return
    reason = _backend_busy_reason(roster)
    if reason is not None:
        _deny_all(roster, reason)
        return
    # "Take now" comes here without waiting: the new controller must not hear
    # a round prepared from this page's screen either.
    _cancel_proactive_preparation(roster)
    _start_check(roster, "final")


def _voice_session_active(manager: Any) -> bool:
    return (
        manager is not None
        and str(getattr(manager, "input_mode", "") or "").lower() == "audio"
        and getattr(manager, "session", None) is not None
    )


async def _end_old_voice_session(roster: _Roster, manager: Any, *, wait_for_reply: bool, gen: int) -> str:
    """End the old controller's voice session before the switch.

    Returns ``"ok"`` to go on, ``"starting"`` when a session start outlasted
    START_WAIT_S, or ``"abandoned"`` when the handover was given up meanwhile
    (then the session is left running).
    """
    # A session still starting binds the controller's socket once it is up:
    # let it finish first, then end it like any other voice session.
    deadline = time.monotonic() + START_WAIT_S
    while (manager is not None and getattr(manager, "is_starting", False) is True
           and time.monotonic() < deadline):
        await asyncio.sleep(0.2)
    if manager is not None and getattr(manager, "is_starting", False) is True:
        return "starting"
    if not _voice_session_active(manager):
        return "ok"
    voice_session = getattr(manager, "session", None)
    if wait_for_reply:
        # Ending a voice session cuts the reply it is generating, so let the
        # text finish first (playback is not waited for).
        try:
            from main_logic.session_state import session_reply_in_progress
            deadline = time.monotonic() + VOICE_REPLY_WAIT_S
            while time.monotonic() < deadline and session_reply_in_progress(getattr(manager, "session", None)):
                await asyncio.sleep(0.2)
        except Exception:
            pass
    if roster.handover_gen != gen:
        return "abandoned"  # cancelled while the reply finished: keep the session
    current = getattr(manager, "session", None)
    if current is not voice_session:
        # Replaced during the wait. Still a voice session: the hot swap at the
        # end of a turn, the same voice chat, so that one is ended. Anything
        # else (an agent callback starting a text session, say) belongs to no
        # handover.
        if not _voice_session_active(manager):
            return "ok"
        voice_session = current
    if roster.holder is not None:
        # A game, theater or visit may have started during the waits: control
        # stays with the controller, so its voice session is left running.
        # One that left meanwhile is taken over, as in _switch.
        reason = _backend_busy_reason(roster)
        if reason is not None:
            _deny_all(roster, reason)
            return "abandoned"
    try:
        manager.active_session_is_idle = False
        task = manager.request_end_session(expected_session=voice_session)
        if isinstance(task, asyncio.Future):
            await asyncio.wait_for(asyncio.shield(task), END_SESSION_WAIT_S)
    except Exception as exc:
        logger.debug("[%s] ending the old controller's voice session: %s", roster.lanlan_name, exc)
    return "ok"


async def _switch(
    roster: _Roster, new: Terminal | None, *, old: Terminal | None,
    priority: _Reservation | None = None,
) -> bool:
    """Move control to ``new``. The holder is switched before ``new`` is told.

    Every wait comes first (ending the old controller's voice session, taking
    the manager's websocket lock). The roster is then checked again and the
    shared state written inside that lock with no await in between, so a
    terminal that left or arrived during a wait is never overwritten and the
    session never points at a socket that is already gone. A handover
    abandoned during the wait (cancelled, denied, a config reload) is not
    carried out.
    """
    # Vacancy recovery validates the candidates under the manager lock.
    if roster.switching or (new is not None and new.role != ROLE_READONLY):
        return False
    queued = new in roster.waiting
    finished = roster.switching = asyncio.Event()
    gen = roster.handover_gen
    expected_reservation = roster.reservation
    try:
        manager = roster.manager()
        if new is not None and not window.matches(new.websocket, roster.lanlan_name, manager):
            _expire(new, manager)
            return False
        if old is not None and old.role == ROLE_CONTROLLER:
            # Busy since the final check was sent: refuse before ending the
            # controller's voice session, which would be cut for nothing.
            reason = _backend_busy_reason(roster) if roster.holder is old else None
            if reason is not None:
                _deny_all(roster, reason)
                return False
            outcome = await _end_old_voice_session(roster, manager, wait_for_reply=roster.take_now, gen=gen)
            if outcome == "abandoned" or roster.handover_gen != gen:
                return False
            if outcome == "starting":
                # Handing over now would let that start bind the old page's
                # socket once it is up: refuse, the requester may ask again.
                _deny_all(roster, "busy")
                return False
            manager = roster.manager()  # saving settings may have rebuilt it meanwhile
        while True:
            lock = getattr(manager, "websocket_lock", None) if manager is not None else None
            async with (lock if lock else contextlib.nullcontext()):
                # Saving settings rebuilds the manager while holding this lock
                # and moves the socket over to the new one. Read it again now
                # that the lock is ours, as accept does, or ``new`` would be
                # written onto the replaced manager. A slot recreated with a
                # fresh lock: wait on that one instead.
                current = roster.manager()
                current_lock = getattr(current, "websocket_lock", None) if current is not None else None
                if current_lock is not lock:
                    manager = current
                    continue
                manager = current
                if new is not None:
                    _prune_stale_requests(roster, manager)
                if roster.handover_gen != gen or not (roster.holder is None or roster.holder is old):
                    return False
                if new is None:
                    if (manager is None or _rosters.get(roster.lanlan_name) is not roster
                            or roster.reservation is not expected_reservation):
                        return False
                    new = _vacancy_reader(roster, manager, priority)
                    if new is None:
                        if any(t.awaiting_profile for t in roster.readers()):
                            roster.profile_vacancy_gen = gen
                        _cancel_reservation(roster)
                        return False
                else:
                    if new.role == ROLE_SUPERSEDED and new.pid:
                        # The requester's own reconnect inherited its place.
                        new = next((t for t in roster.waiting
                                    if t.role == ROLE_READONLY and t.pid == new.pid), new)
                    if (new.role != ROLE_READONLY or new.awaiting_profile
                            or (queued and new not in roster.waiting)
                            or (old is not None and roster.declined(new))):
                        return False
                    if not window.matches(new.websocket, roster.lanlan_name, manager):
                        _expire(new, manager)
                        return False
                    if _reload_stale(roster, new, manager):
                        return False
                if roster.holder is not None:
                    # A visit (or game, theater) may have started since the
                    # final check was sent: control stays with ``old``. Not
                    # when ``old`` left during the wait: that is a takeover.
                    reason = _backend_busy_reason(roster)
                    if reason is not None:
                        _deny_all(roster, reason)
                        return False
                if roster.session_id_map is not None:
                    roster.session_id_map[roster.lanlan_name] = new.session_uuid
                if manager is not None:
                    # Binding a live socket ends a reload wait, as on accept:
                    # otherwise start_session stays dropped for the new controller.
                    if getattr(manager, "_reload_pending", False):
                        manager._reload_pending = False
                    manager.websocket = new.websocket
                previous = roster.holder
                roster.set_holder(new)
                new.role = ROLE_CONTROLLER
                break
        # Settle the roster before any await: a request arriving during the
        # callbacks below is then judged against the new controller, and its
        # check reaches ``new`` after the role frame.
        dropped = [t for t in roster.waiting if t is not new]
        roster.waiting.clear()
        _cancel_reservation(roster)
        _stop_cycle_timers(roster)
        roster.check = None
        roster.approved = False
        roster.take_now = False
        _clear_opening(roster)
        _install_mirror(roster, new.websocket)
        demoted = previous is not None and previous.role == ROLE_CONTROLLER
        if demoted:
            _end_action_scope(previous)
            previous.role = ROLE_READONLY
            _send_control(previous, "role", role=ROLE_READONLY)
            # The demoted page stops its audio, but its voice_play_end is now
            # a read-only frame and dropped: close the playback gate here, or
            # proactive delivery waits for the watchdog. ``new`` was read-only
            # and played nothing, so this only ends the old page's playback.
            _end_playback(roster, manager)
        _send_control(new, "role", role=ROLE_CONTROLLER)
        _grant_action_scope(new)
        for terminal in dropped:
            _send_control(terminal, "denied", reason="another_request")
        logger.info("[%s] input control handed to another terminal (%d read-only)",
                    roster.lanlan_name, len(roster.readers()))
        if demoted and previous.on_demoted is not None:
            try:
                await previous.on_demoted()
            except Exception as exc:
                logger.debug("[%s] demoted terminal cleanup failed: %s", roster.lanlan_name, exc)
        # Nothing to catch up on a socket already being closed (its backlog
        # overflowed with the role frame): the page reconnects and gets it then.
        if new.on_promoted is not None and not new.closing:
            try:
                await new.on_promoted()
            except Exception as exc:
                logger.debug("[%s] promoted terminal catch-up failed: %s", roster.lanlan_name, exc)
        return True
    finally:
        roster.switching = None
        finished.set()
        if (roster.take_now and roster.approved and roster.check is None
                and roster.waiting and roster.holder is not None):
            # A take-now approved while this switch ran its callbacks was
            # turned away (one switch at a time) and has no poll to retry it:
            # ask the controller again now. A cancelled or denied request has
            # cleared ``approved``.
            _spawn(_final_phase(roster))


def _end_playback(roster: _Roster, manager: Any) -> None:
    try:
        is_voice_playing = getattr(manager, "_is_voice_playing", None)
        if callable(is_voice_playing) and is_voice_playing():
            manager.on_voice_playback_signal(playing=False, turn_id="", source="terminal_demoted")
    except Exception as exc:
        logger.debug("[%s] clearing playback on demotion failed: %s", roster.lanlan_name, exc)
