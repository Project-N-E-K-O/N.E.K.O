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

"""The visit side of the display socket ``/ws/{lanlan_name}`` (design §4.5, PR-09b).

``websocket_router`` hands the visit actions to this module and imports it
lazily (only when a visit action arrives or a visit owns the character), so
ordinary chat never loads the visit package:

* ``visit_bind`` (:func:`handle_bind`): the main gate is the connection's
  real peer address (loopback, no proxy mode, no forwarding header), then
  the same CSRF token and Origin / Host allow-list as the local HTTP
  endpoints. A bound connection is marked on the connection object itself
  (:data:`utils.visit_route_state.VISIT_SOCKET_BOUND_ATTR`, never a global)
  and gets the frames it missed: ``invite_ready`` / ``visit_invite`` of a
  live visit and, for every visit of this character whose
  ``state.json.debrief_chip_pending`` is set, the debrief block its current
  choice owes (chips, preview, preview while committing, failure block)
  followed by its state frame (``debrief.owed_block``).
* ``visit_debrief_chip_ack`` (:func:`handle_chip_ack`): remembered per
  connection only; it never clears ``debrief_chip_pending``.
* the visit downlink (``visit_*`` frames, debrief chips) goes to bound
  connections only (:func:`is_bound`, used by ``host_port``).
* :func:`refuse_unbound` answers ``status{VISIT_E_UNAUTHORIZED}`` to input
  from an unbound connection while a visit owns the character.
* :func:`finalize_on_goodbye`: a global goodbye (``goodbye_state{active}``)
  finalizes the live visit with ``goodbye`` (OD-25).

A display socket going away never finalizes a visit: the transport WS is the
only source of a grace period (PR-07).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import secrets
from typing import Any, Optional

from config.ws_events import WsEventType
from utils.logger_config import get_module_logger
from utils.visit_route_state import (
    VISIT_SOCKET_BOUND_ATTR,
    VISIT_SOCKET_DELIVERED_ATTR,
    VISIT_SOCKET_SENT_ATTR,
)

logger = get_module_logger(__name__, "Main")

_SEND_TIMEOUT_S = 2.0
_UNAUTHORIZED = "VISIT_E_UNAUTHORIZED"

_replays: set[asyncio.Task] = set()
"""Bind replays in flight (kept referenced until done)."""

_desktop_run_id: Optional[str] = None
_desktop_run_lock: Optional[asyncio.Lock] = None
_desktop_run_local_task: Optional[asyncio.Task[int]] = None
"""Local half of the current restart cleanup (what ``visit_bind`` waits for)."""
_desktop_run_reset_task: Optional[asyncio.Task[Optional[Exception]]] = None
"""The whole current restart cleanup, local then remote (what room admission waits for)."""


def _desktop_lock() -> asyncio.Lock:
    global _desktop_run_lock
    if _desktop_run_lock is None:
        _desktop_run_lock = asyncio.Lock()
    return _desktop_run_lock


def _unfinished_reset() -> Exception:
    from main_routers.visit_router.credentials import VisitServersUnreachable

    return VisitServersUnreachable("desktop_restart_reset")


async def _reset_local_invites(previous: Optional[asyncio.Task]) -> int:
    """End this backend's unused host invitations once the preceding run's local reset retired."""
    if previous is not None:
        await asyncio.wait([previous])
    from main_routers.visit_router import runtime

    return await runtime.reset_pending_host_invites_for_desktop_restart()


async def _perform_desktop_run_reset(local: asyncio.Task[int], previous: Optional[asyncio.Task]) -> Optional[Exception]:
    """Finish one restart cleanup: ``local``, then the remote bulk cancel once the preceding cleanup retired.

    Returns None once both are done, else the failure: a Servers error as
    raised (login required, banned, unreachable), anything else as an
    unfinished reset -- the same contract as the startup invitation reset.
    """
    from main_routers.visit_router import credentials, runtime

    try:
        reset = await asyncio.shield(local)
        if previous is not None:
            # Remote cancels stay in run order: an older one landing late could void a fresh invitation.
            await asyncio.wait([previous])
        # Connect scopes this bulk reset by both the authenticated account and
        # X-Client-Id, the stable local installation id (not the public OAuth client id).
        # Host rooms that still hold a verified peer are active; the local reset
        # above only ended pending invitations.  Tell the endpoint to preserve
        # those rooms so the bulk cleanup cannot revoke their renewals.
        active_visit_ids = runtime.active_host_visit_ids()
        if active_visit_ids:
            cancelled = await credentials.cancel_pending_host_invites(
                active_visit_ids=active_visit_ids,
            )
        else:
            cancelled = await credentials.cancel_pending_host_invites()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - Returned to the admission fence, which retries it.
        logger.warning("visit display: desktop restart invitation reset failed: %s", type(exc).__name__)
        return exc if isinstance(exc, credentials.VisitServersError) else _unfinished_reset()
    if reset or cancelled:
        logger.info(
            "visit display: desktop restart reset %d local and %d remote pending invitation(s)",
            reset,
            cancelled,
        )
    return None


def _start_desktop_run_reset(name: str) -> None:
    """Start a cleanup chained behind the current one (call under the ordering lock)."""
    global _desktop_run_local_task, _desktop_run_reset_task
    local = asyncio.create_task(_reset_local_invites(_desktop_run_local_task), name=f"{name}-local")
    previous = _desktop_run_reset_task
    _desktop_run_local_task = local
    _desktop_run_reset_task = asyncio.create_task(_perform_desktop_run_reset(local, previous), name=name)


def _reset_failure(cleanup: asyncio.Task[Optional[Exception]]) -> Optional[Exception]:
    """The failure of a finished cleanup (a cancelled one counts as unfinished)."""
    return _unfinished_reset() if cleanup.cancelled() else cleanup.result()


async def _reset_for_new_desktop_run(message: Any) -> None:
    """Invalidate unused invites once per Electron process, without holding the ordering lock during I/O.

    Only the local reset is awaited: it must retire before the bind replays
    the live visit, or the old invitation would reach the new page.  The
    remote bulk cancel (up to the Servers timeout) keeps running in the
    background so it never stalls the display socket's receive loop;
    :func:`wait_desktop_restart_reset` fences room creation on it.
    """
    global _desktop_run_id, _desktop_run_local_task, _desktop_run_reset_task
    run_id = message.get("desktop_run_id") if isinstance(message, dict) else None
    if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
        return
    async with _desktop_lock():
        previous = _desktop_run_id
        cleanup = _desktop_run_reset_task
        if previous is None:
            _desktop_run_id = run_id
            _desktop_run_local_task = _desktop_run_reset_task = None
            return
        if previous == run_id and cleanup is None:
            return
        if previous != run_id:
            _desktop_run_id = run_id
            _start_desktop_run_reset("visit-desktop-restart-reset")
        elif cleanup.done() and _reset_failure(cleanup) is not None:
            _start_desktop_run_reset("visit-desktop-restart-reset-retry")
        local = _desktop_run_local_task
    if local is not None:
        await asyncio.wait([local])


async def wait_desktop_restart_reset() -> Optional[Exception]:
    """Before minting a room, finish (and once retry) the current desktop-run cleanup.

    Returns None once it is done, else the Servers error to answer with
    (signed out -> ``409 VISIT_LOGIN_REQUIRED``, like the startup reset).
    This is the admission fence that prevents a delayed bulk cancel from
    invalidating an invitation created after the new renderer already bound.
    """
    retried = False
    while True:
        async with _desktop_lock():
            cleanup = _desktop_run_reset_task
            if cleanup is None:
                return None
            if cleanup.done():
                failure = _reset_failure(cleanup)
                if failure is None or retried:
                    return failure
                _start_desktop_run_reset("visit-desktop-restart-reset-admission-retry")
                cleanup = _desktop_run_reset_task
                retried = True
        await asyncio.wait([cleanup])
        failure = _reset_failure(cleanup)
        if failure is None or retried:
            return failure


def is_bound(websocket: Any) -> bool:
    """Whether ``websocket`` passed ``visit_bind`` (False for None or a fake without the mark)."""
    return websocket is not None and getattr(websocket, VISIT_SOCKET_BOUND_ATTR, False) is True


_bound_only_write: contextvars.ContextVar[bool] = contextvars.ContextVar("visit_bound_only_write", default=False)


@contextlib.contextmanager
def bound_only_write():
    """Mark a visit display write: it is meant for bound connections only.

    Lets whatever observes the socket's sends (the multi-terminal copy in
    ``main_routers/terminal_control.py``) hold back frames of any type, such as
    debrief ``chat_blocks``, from connections that did not pass ``visit_bind``.
    """
    token = _bound_only_write.set(True)
    try:
        yield
    finally:
        _bound_only_write.reset(token)


def writing_bound_only() -> bool:
    """Whether the current task is inside :func:`bound_only_write`."""
    return _bound_only_write.get()


def _delivered(websocket: Any) -> set:
    delivered = getattr(websocket, VISIT_SOCKET_DELIVERED_ATTR, None)
    if not isinstance(delivered, set):
        delivered = set()
        setattr(websocket, VISIT_SOCKET_DELIVERED_ATTR, delivered)
    return delivered


def bind_allowed(websocket: Any, message: Any) -> bool:
    """Both gates of ``visit_bind``: loopback peer first, then token + Origin / Host."""
    from config import AUTOSTART_CSRF_TOKEN
    from main_routers.visit_router.local_guard import local_peer_allowed, websocket_origin_allowed

    client = getattr(websocket, "client", None)
    client_host = getattr(client, "host", None)
    headers = getattr(websocket, "headers", None) or {}
    if not local_peer_allowed(client_host, headers):
        return False
    url = getattr(websocket, "url", None)
    if not websocket_origin_allowed(headers.get("origin", ""), getattr(url, "hostname", None)):
        return False
    token = message.get("csrf_token") if isinstance(message, dict) else None
    return bool(
        isinstance(token, str) and token and AUTOSTART_CSRF_TOKEN
        and secrets.compare_digest(token, AUTOSTART_CSRF_TOKEN)
    )


def _sent(websocket: Any) -> set:
    sent = getattr(websocket, VISIT_SOCKET_SENT_ATTR, None)
    if not isinstance(sent, set):
        sent = set()
        setattr(websocket, VISIT_SOCKET_SENT_ATTR, sent)
    return sent


def record_sent(websocket: Any, payload: dict) -> None:
    """Remember a ``chat_blocks`` frame written on this connection (an ack is only taken for one of them)."""
    request_id = payload.get("request_id") if isinstance(payload, dict) else None
    if payload.get("type") == "chat_blocks" and isinstance(request_id, str) and request_id:
        _sent(websocket).add(request_id)


async def _send(websocket: Any, payload: dict) -> bool:
    try:
        with bound_only_write():
            await asyncio.wait_for(websocket.send_text(json.dumps(payload, ensure_ascii=False)), _SEND_TIMEOUT_S)
        record_sent(websocket, payload)
        return True
    except Exception as exc:  # noqa: BLE001 - page is absent or stuck: replay on the next bind
        logger.debug("visit display: %s not written: %s", payload.get("type"), type(exc).__name__)
        return False


async def _send_status(websocket: Any, code: str, details: Optional[dict] = None) -> bool:
    message = json.dumps({"code": code, "details": dict(details or {})}, ensure_ascii=False)
    return await _send(websocket, WsEventType.STATUS.frame(message=message))


async def refuse(websocket: Any, request_id: Any = None, *, reason: Optional[str] = None) -> None:
    """``status{VISIT_E_UNAUTHORIZED}`` on this connection (with the request id / reason when given)."""
    details: dict = {"request_id": request_id} if isinstance(request_id, str) and request_id else {}
    if reason:
        details["reason"] = reason
    await _send_status(websocket, _UNAUTHORIZED, details)


async def refuse_orphan_line(websocket: Any, request_id: Any = None) -> None:
    """``status{VISIT_INPUT_REFUSED_WRAPUP}`` for a visit-tagged line no visit took (route released at ``ending``)."""
    details = {"request_id": request_id} if isinstance(request_id, str) and request_id else {}
    await _send_status(websocket, "VISIT_INPUT_REFUSED_WRAPUP", details)


async def refuse_unbound(websocket: Any, message: Any) -> bool:
    """Refuse input of an unbound connection while a visit owns the character; True if refused."""
    if is_bound(websocket):
        return False
    request_id = message.get("request_id") if isinstance(message, dict) else None
    await refuse(websocket, request_id)
    return True


async def handle_bind(websocket: Any, character_name: str, message: Any) -> bool:
    """``visit_bind``: authorize this connection and replay what it missed (in the background)."""
    if is_bound(websocket):
        # Bind once per connection: duplicate binds do not rescan or repush (a reconnect is a new connection and replays as usual)
        return True
    if not bind_allowed(websocket, message):
        logger.warning("visit display: %s (bind refused)", _UNAUTHORIZED)
        # reason lets the page distinguish a rejected bind from rejected frames on an unbound connection (screen frames, playback progress): only the former warrants refreshing the token and retrying
        await refuse(websocket, reason="bind_refused")
        return False
    await _reset_for_new_desktop_run(message)
    setattr(websocket, VISIT_SOCKET_BOUND_ATTR, True)
    _delivered(websocket)
    from main_routers.visit_router import runtime

    rt = runtime.get_runtime(str(character_name or ""))
    if rt is not None:
        # Queue in sync with the marker in the peer session's ordered display queue: earlier queued frames go first and later stage frames follow,
        # so an old snapshot cannot appear after a new stage
        rt.replay_for_bind()
    # Chip replay must read from disk (state.json): run it in the background so it does not hold up this connection's receive loop
    task = asyncio.ensure_future(replay_chips(websocket, str(character_name or "")))
    _replays.add(task)
    task.add_done_callback(_replays.discard)
    return True


async def replay_chips(websocket: Any, character_name: str) -> None:
    """Debrief chips a freshly bound connection gets again (live invite frames go through the runtime)."""
    try:
        await _replay_chips(websocket, character_name)
    except Exception as exc:  # noqa: BLE001 - if unreadable, wait for the next bind or startup reconciliation
        logger.warning("visit display: chip replay failed: %r", exc)


async def _pending_debriefs(character_name: str) -> list[dict]:
    """``state.json`` of every visit of ``character_name`` whose chips are still owed (oldest id first)."""
    from main_logic.visit import local_chars
    from main_logic.visit.spool import STATE_SUFFIX, VisitSpool
    from main_routers.visit_router import runtime

    from main_routers.visit_router.accounts import own_visit_uid

    # Partition by community account: replay only sessions for the currently signed-in account (do not show someone else's chips when a shared computer changes accounts or signs out)
    own_uid = await own_visit_uid()
    config_dir = runtime.runtime_deps().config_dir()
    pending: list[dict] = []
    names: dict[str, Optional[str]] = {}
    for visit_id in await VisitSpool.list_visit_ids(config_dir, (STATE_SUFFIX,)):
        # Replay sessions that are still registered (shutdown in progress) too: the chip marker is persisted, and the page may reconnect during shutdown without binding,
        # leaving no later replay opportunity; if this duplicates shutdown delivery, the frontend deduplicates by request_id
        try:
            state = await VisitSpool(config_dir, visit_id).read_state()
        except Exception as exc:  # noqa: BLE001 - one broken session must not block the rest
            logger.debug("visit display: state of %s unreadable: %s", visit_id[:6], type(exc).__name__)
            continue
        if state is None or not state.get("debrief_chip_pending") or state.get("own_uid") != own_uid:
            continue
        uid = state["own_char_uid"]
        if uid not in names:
            # Resolve the current name by uid: chips follow a rename; do not deliver if the character was deleted
            names[uid] = await local_chars.resolve_char_name(uid)
        if names[uid] == character_name:
            pending.append(state)
    return pending


async def _replay_chips(websocket: Any, character_name: str) -> None:
    from main_routers.visit_router.accounts import own_visit_uid
    from main_routers.visit_router.local_context import prompt_lang

    delivered = _delivered(websocket)
    lang = prompt_lang()
    for scanned in await _pending_debriefs(character_name):
        if await own_visit_uid() != scanned["own_uid"]:
            # If the user signs out or changes accounts during the scan, do not send the previous account's chips to this page
            return
        if not await _replay_one(websocket, character_name, scanned["visit_id"], scanned["own_uid"], delivered, lang):
            return


async def _replay_one(websocket: Any, character_name: str, visit_id: str, owner: str, delivered: set,
                      lang: Optional[str]) -> bool:
    """Replay one visit's owed block under its debrief lock; False stops the replay of this connection."""
    from main_logic.visit.spool import VisitSpool
    from main_routers.visit_router import debrief, runtime
    from main_routers.visit_router.accounts import own_visit_uid

    # Use the same lock as /debrief/choice and reread under the lock: if another page just chose "do not save", completed a write, or abandoned it after the scan,
    # do not push a stale preview body and its invalid buttons from the old snapshot to this page
    async with debrief._visit_lock(visit_id):
        try:
            state = await VisitSpool(runtime.runtime_deps().config_dir(), visit_id).read_state()
        except Exception as exc:  # noqa: BLE001 - one unreadable session must not block the rest
            logger.debug("visit display: state of %s unreadable: %s", visit_id[:6], type(exc).__name__)
            return True
        if state is None or not state.get("debrief_chip_pending") or state.get("own_uid") != owner:
            return True
        from main_logic.visit import local_chars

        try:
            async with contextlib.AsyncExitStack() as stack:
                # Hold this cat's lifecycle and account identity from name/account checks through delivery: a rename in between (old name now belongs to another cat) or an account switch cannot slip through
                if not await debrief._pin_push(stack, state):
                    return True
                if await local_chars.resolve_char_name(state["own_char_uid"]) != character_name:
                    # If this cat is renamed while waiting for the lock (the old name may now belong to another cat), this connection is no longer its page; its new-name bind will replay it
                    return True
                if await own_visit_uid() != owner:
                    # If the user signs out or switches accounts while waiting for the lock (another page is generating / submitting), this page must not receive the previous account's block (final account check)
                    return False
                # Reread after verifying identity: "forget this person" does not use this lock and may run during one of the awaits above, so it could invalidate the preview just cleared
                fresh = await debrief.reread_for_delivery(state)
                if fresh is None or not fresh.get("debrief_chip_pending"):
                    return True
                return await _send_owed(websocket, character_name, fresh, delivered, lang, own_visit_uid)
        except TimeoutError:
            # If delivery for this session exceeds the timeout, truncate this session and replay it on the next bind; continue with the next one
            # (If an account switch is in progress, the next _pin_push returns False at negligible cost.)
            logger.info("visit display: replay of %s took longer than the account hold limit; cut off", visit_id[:6])
            return True


async def _send_owed(websocket: Any, character_name: str, state: dict, delivered: set, lang: Optional[str],
                     own_visit_uid: Any) -> bool:
    """Send the block ``state`` owes (unless delivered on this connection) and its state frame."""
    from main_routers.visit_router.debrief import CHIP_CHOICES, owed_block

    visit_id = state["visit_id"]
    # Deliver according to current state: chip / preview block / write-in-progress preview block / write-failure block (all content from state.json, zero LLM calls)
    owed = owed_block(state, lang)
    if owed is None:
        return True
    request_id, blocks, frame = owed
    if request_id not in delivered:
        # "Unexpected interruption" is sent only with a chip (including generating:diary, which also delivers a chip), matching startup reconciliation
        if state["finalized"] == "crash" and state["debrief_choice"] in CHIP_CHOICES:
            if not await _send_status(websocket, "VISIT_INTERRUPTED_LAST_TIME", {"visit_id": visit_id}):
                # If the notice cannot be sent (connection stalled / disconnected), do not send the chip alone and do not try later ones; replay everything with the notice on the next visit_bind
                return False
            if await own_visit_uid() != state["own_uid"]:
                return False  # If the user signs out or switches accounts during the await that sends the notice, do not send the chip
        if not await _send(websocket, chat_blocks_frame(blocks, request_id=request_id, source_name=character_name)):
            return False
    if frame is not None:
        # State frames are not deduplicated by request_id: use them to correct buttons for an identical block already on the page (which the frontend skipped as a duplicate during reconnect)
        await _send(websocket, frame)
    from main_routers.visit_router.debrief import settled_after_delivery

    # Post-send check: if "forget this person" invalidated this session during delivery, send a chosen frame so the page ultimately disables it
    correction = await settled_after_delivery(state, request_id)
    if correction is not None:
        await _send(websocket, correction)
    return True


def chat_blocks_frame(blocks: list, *, request_id: str, source_name: str) -> dict:
    """The ``chat_blocks`` frame of a system message (same shape as ``SessionManager.render_chat_blocks``)."""
    return WsEventType.CHAT_BLOCKS.frame(
        blocks=[dict(block) for block in blocks if isinstance(block, dict)],
        request_id=request_id,
        metadata={"source": "system", "source_name": source_name or "", "passthrough": True},
    )


async def handle_chip_ack(websocket: Any, character_name: str, message: Any) -> None:
    """``visit_debrief_chip_ack``: remember it on this connection when it names the owed block."""
    from main_logic.visit.spool import VisitSpool
    from main_routers.visit_router import runtime
    from main_routers.visit_router.debrief import owed_request_id
    from utils.visit_wire import VISIT_ID_RE

    if not is_bound(websocket) or not isinstance(message, dict):
        return
    visit_id = message.get("visit_id")
    request_id = message.get("request_id")
    if not isinstance(visit_id, str) or VISIT_ID_RE.fullmatch(visit_id) is None or not isinstance(request_id, str):
        return
    try:
        state = await VisitSpool(runtime.runtime_deps().config_dir(), visit_id).read_state()
    except Exception:  # noqa: BLE001 - if unreadable, do not record it; replay on the next bind
        return
    if state is None or not state.get("debrief_chip_pending"):
        return
    # Accept only the block that should be delivered in the current state: a late ack for an old chip must not mark the next undelivered block as delivered;
    # also accept only blocks actually sent on this connection: an early ack must not skip a chip that has not yet been replayed to this connection
    if request_id == owed_request_id(state) and request_id in _sent(websocket):
        _delivered(websocket).add(request_id)


def visit_owns_input(character_name: str) -> bool:
    """Whether the visit route is the character's active external route (cheap, no visit import)."""
    from utils.external_route_registry import get_active_external_route
    from utils.visit_route_state import VISIT_ROUTE_KIND

    spec = get_active_external_route(character_name)
    return spec is not None and spec.kind == VISIT_ROUTE_KIND


def finalize_on_goodbye(character_name: str) -> bool:
    """``goodbye_state{active:true}`` while visiting: finalize with ``goodbye`` (OD-25); True if started."""
    from main_routers.visit_router import runtime

    if not runtime.is_visit_route_active(character_name):
        return False
    rt = runtime.get_runtime(character_name)
    return bool(rt is not None and rt.request_finalize("goodbye"))


async def end_visits_with_peer(peer_uid: str) -> int:
    """``on_blocked`` hook of ``/contacts/block``: end every live visit with ``peer_uid`` (``peer_blocked``)."""
    from main_routers.visit_router import runtime

    ended = 0
    peer_uid = str(peer_uid or "").lower()
    for rt in runtime.live_runtimes():
        peer = rt.peer
        if peer is not None and str(peer.uid).lower() == peer_uid and rt.request_finalize("peer_blocked"):
            ended += 1
    return ended


def _reset_for_tests() -> None:
    global _desktop_run_id, _desktop_run_lock, _desktop_run_local_task, _desktop_run_reset_task
    for task in list(_replays):
        task.cancel()
    _replays.clear()
    _desktop_run_id = None
    _desktop_run_lock = None
    for task in (_desktop_run_local_task, _desktop_run_reset_task):
        if task is not None and not task.done():
            task.cancel()
    _desktop_run_local_task = _desktop_run_reset_task = None
