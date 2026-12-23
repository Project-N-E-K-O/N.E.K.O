"""One invited, visible player. The extension never selects a role or receives chat data."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from fastapi import WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from config.ws_events import WsEventType
from main_logic.role_runtime import resources, settings
from main_logic.role_runtime.viewing_branch import ViewingBranch
from main_logic.watch_together.caption_activity import ReadingBudget
from main_logic.watch_together.visible_player import VisiblePlayer, reading_ms
from utils.deployment import has_forwarding_metadata, is_behind_proxy, is_remote_backend_deployment
from utils.external_route_registry import is_external_route_active
from utils.theater_activity import is_theater_active
from utils.token_tracker.call_context import llm_call_context

from . import shared_state, terminal_control
from .browser_pairing import PairingBook


def _local(socket):
    return (
        socket.client is not None and socket.client.host in {"127.0.0.1", "::1"}
        and socket.url.hostname in {"127.0.0.1", "::1", "localhost"}
        and not has_forwarding_metadata(socket.headers)
    )


def paired_caption_extension(scope) -> bool:
    """A desktop-only origin registration for this WebSocket and no other route."""
    extension = settings.browser_extension()
    if (not extension or scope.get("type") != "websocket" or scope.get("scheme") != "ws"
            or scope.get("path") != "/ws/companion/visible" or scope.get("root_path")
            or scope.get("query_string") or is_remote_backend_deployment() or is_behind_proxy()):
        return False
    socket = HTTPConnection(scope)
    return (
        _local(socket) and socket.headers.getlist("origin") == [f"chrome-extension://{extension}"]
        and len(socket.headers.getlist("host")) == 1 and socket.url.hostname == "127.0.0.1"
    )


def _eligible(invitation):
    if not invitation or not invitation.current() or not _local(invitation.controller):
        return False
    manager = invitation.owner.manager
    work = invitation.owner.component("work")
    return (
        work is not None and work.mode == "game" and work.invited and not work.quiet
        and terminal_control.current_viewing_controller(manager) is not None
        and not getattr(manager, "_takeover_token", None)
        and not is_external_route_active(manager.lanlan_name) and not is_theater_active(manager.lanlan_name)
    )


def _target():
    found = None
    for manager in shared_state.get_session_manager().values():
        owner = getattr(manager, "_role_runtime", None)
        view = owner and owner.component("viewing")
        invite = view and view.invitation
        if invite and time.monotonic() < invite.expires and _eligible(invite):
            if found is not None:  # No guessing between two live desktop invitations.
                return None
            found = invite
    return found


def _unique(items):
    body = dict(items)
    if len(body) != len(items):
        raise ValueError
    return body


async def _receive(socket, timeout):
    async with asyncio.timeout(timeout):
        raw = await socket.receive_text()
    if len(raw) > 4096:
        raise ValueError
    body = json.loads(raw, object_pairs_hook=_unique)
    if type(body) is not dict:
        raise ValueError
    return body


@dataclass(frozen=True, slots=True, repr=False)
class _ReadingWindow:
    """The sole paint awaiting continuous visibility, without subtitle evidence."""

    seq: int
    at: int
    mounted: float
    needed: int
    line: str

    def expired(self, now: float) -> bool:
        return (now - self.mounted) * 1000 > self.needed + 350

    def confirms(self, at: int, played: int, now: float) -> bool:
        # The observer cannot advance the host clock. The receipt cannot
        # create a new window, recover a stale paint or extend this one.
        return (
            self.needed <= at - self.at <= self.needed + 350
            and self.needed <= (now - self.mounted) * 1000 <= self.needed + 350
            and type(played) is int and played >= self.needed
            and abs(played - (at - self.at)) <= 150
        )


class Viewing:
    """A page can only publish a quip that was visible through a readable gap."""

    def __init__(self, socket, channel, invite, budget):
        self.socket = socket
        self.channel = channel
        self.invitation = invite
        self.manager = invite.owner.manager
        self.view = invite.owner.component("viewing")
        self.session = invite.session
        self.config = self.manager._config_manager
        self.branch = ViewingBranch(self.manager)
        self.owner = asyncio.current_task()
        self.budget = budget
        self.closed = False
        self.paused = True
        self.last_stamp = 0
        self.player = self.pending = self.displayed = self._reading = self._rate = None
        self._shown_at = self._speech = None
        self._sending = asyncio.Lock()
        self._display_timer = self._cancelling = None

    def current(self):
        return (
            not self.closed and self.view.browser is self and _eligible(self.invitation)
            and self.manager._config_manager is self.config and self.branch.current()
            and shared_state.get_session_manager().get(self.manager.lanlan_name) is self.manager
            and paired_caption_extension(self.socket.scope)
        )

    def interrupt(self):
        self._retract()
        if self.player is not None:
            self.player.interrupt()
        if self._shown_at != self.invitation.owner.input_revision - 1:
            self._forget()

    def _forget(self):
        self._shown_at = self._speech = None
        self.branch.forget()

    def _remember(self, window):
        self._forget()
        ttl = 15.0 - (time.monotonic() - self.displayed[1])
        if ttl > 0 and self.branch.shown(window.line, ttl):
            self._shown_at = self.invitation.owner.input_revision
            self._speech = getattr(self.manager, "current_speech_id", None)
            self.budget.followup_ready += 1

    def follow_up(self, turn):
        speech = getattr(self.manager, "current_speech_id", None)
        if self._shown_at != turn.revision - 1 or not self.current():
            return None
        if self._speech != speech and not (
            turn.source == "voice" and turn.speech_rotation == (self._speech, speech)
        ):
            return None

        def read():
            # Text prepares before its own rotation, independent ASR after.
            if turn.source == "voice" and speech != getattr(self.manager, "current_speech_id", None):
                return None
            if turn.current() and self._shown_at == turn.revision - 1 and self.current():
                if fact := self.branch.read():
                    return json.dumps({"character_activity": fact}, ensure_ascii=False, separators=(",", ":"))
            return None

        return read

    def _watch_display(self):
        # Native onset, independent ASR and playback do not all pass through
        # begin_input. Only watch during the short lifetime of a real offer.
        if self._display_timer is not None:
            self._display_timer.cancel()
            self._display_timer = None
        if self.closed or (self.pending is None and self.displayed is None):
            return
        delay = 0.016 if self.pending is not None else 0.05
        self._display_timer = asyncio.get_running_loop().call_later(delay, self._check_display)

    def _check_display(self):
        self._display_timer = None
        if self.closed or (self.pending is None and self.displayed is None):
            return
        now = time.monotonic()
        if self.displayed is not None and now - self.displayed[1] > 3.2:
            self._end_display()
        expired = self.pending is not None and now - self.pending[2] > 0.5
        if self.pending is not None:
            # Recheck the exact offered fragment during the unacknowledged
            # interval, even when the page has stopped reporting new frames.
            invalid = expired or self.player.read() is not self.pending[1]
        else:
            invalid = not self.player.still_welcome() or (self._reading is not None and self._reading.expired(now))
        if invalid:
            self._retract(expired=expired)
        else:
            self._watch_display()

    def _end_display(self):
        if self._reading is not None:
            self.budget.insufficient += 1
            self._reading = None
        self.displayed = None

    def _retract(self, *, expired=False):
        """Retire before any await. A confirmed receipt can still answer a follow-up."""
        if self.closed or self._cancelling is not None:
            return
        sequences = []
        if self.pending is not None:
            seq, item, _ = self.pending
            self.pending = None
            self.player.discard(item, expired=expired)
            sequences.append(seq)
        if self.displayed is not None:
            sequences.append(self.displayed[0])
            self._end_display()
        if not sequences:
            return
        self._watch_display()

        async def cancel():
            try:
                for seq in sequences:
                    await self.send({"kind": "cancel", "seq": seq})
            except Exception:
                # The extension also clears the overlay on disconnect.
                self.close()
            finally:
                self._cancelling = None

        self._cancelling = asyncio.create_task(cancel())

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._watch_display()
        if self._cancelling is not None and self._cancelling is not asyncio.current_task():
            self._cancelling.cancel()
        self._forget()
        if self.view.browser is self:
            self.view.browser = None
        if self.player is not None:
            self.player.close()
        self.branch.close()
        self.pending = None
        self._end_display()
        if self.owner is not asyncio.current_task():
            self.owner.cancel()

    async def start(self):
        from main_logic.watch_together.preparation import session_language

        async with asyncio.timeout(5):
            cfg = await self.config.aget_model_api_config("conversation")
        if not self.current() or not cfg.get("model"):
            return
        self.player = VisiblePlayer(
            self.manager, branch=self.branch, current=self.current, budget=self.budget,
            cfg=dict(cfg), persona=str(getattr(self.manager, "character_prompt", "") or ""),
            character=self.manager.lanlan_name, language=session_language(self.manager),
        )
        await self.send({"kind": "ready"})
        # A ready socket does not prove the extension started observing.
        # A changed source or a rejected frame must preserve built-in state.
        observing = False
        first = True
        while self.current():
            body = await _receive(self.channel, 15 if first else 25 if self.paused else 2)
            first = False
            if body.get("kind") == "revoke" or not self.current():
                break
            if self.paused and body == {"kind": "idle"}:
                continue
            await self.accept(body, opening=not observing)
            if not observing and body["kind"] == "resume" and self.current():
                self.view.browser_started()
                observing = True

    async def send(self, body):
        # A user input can beat the return of send_json(line). Keep the
        # cancellation behind that write without blocking the user's turn.
        async with asyncio.timeout(0.25), self._sending:
            if not self.closed:
                await self.channel.send_json(body)

    async def _receipt(self, body, seq, at):
        now = time.monotonic()
        phase = body.get("phase")
        if phase == "readable":
            window = self._reading
            if window is None or window.seq != seq:
                return
            if (len(body) != 4 or at < self.last_stamp or not window.confirms(at, body.get("played"), now)
                    or not self.player.still_welcome()):
                self._retract()
                return
            self.last_stamp = at
            self._reading = None
            self.budget.readable += 1
            self._remember(window)
            return

        legacy = len(body) == 2
        if not legacy and (phase != "mounted" or len(body) != 3):
            return
        if self.pending is None or seq != self.pending[0]:
            return
        _, item, started = self.pending
        self.pending = None
        # Port order permits an earlier sample in the same gap, never
        # a paint that predates an already forwarded observation.
        if at < self.last_stamp or now - started > 0.5 or not self.player.receipt(item):
            self.player.discard(item, expired=now - started > 0.5)
            await self.send({"kind": "cancel", "seq": seq})
            return
        self.last_stamp = at
        self.displayed = seq, started
        if legacy:
            # A pre-upgrade observer confirms paint only. It may show text,
            # but cannot authorize a follow-up or refresh an earlier one.
            self.budget.legacy_paints += 1
            return
        # The two receipts can encounter different forwarding delays. Anchor
        # the paint on our monotonic clock, never earlier than the offer.
        delay = max(0, time.time_ns() // 1_000_000 - at) / 1000
        self._reading = _ReadingWindow(seq, at, max(started, now - delay), reading_ms(item.line), item.line)

    async def accept(self, body, *, opening=False):
        at = body.pop("at", None)
        kind, seq = body.get("kind"), body.get("seq")
        if type(at) is not int:
            raise ValueError
        age = time.time_ns() // 1_000_000 - at
        # A first sample can replace the built-in movie. Do not let a
        # buffered sample do so past the extension's 300 ms send deadline.
        if not -50 <= age <= 350 or (opening and kind == "resume" and age >= 300):
            raise ValueError
        if type(seq) is not int or seq < 1:
            raise ValueError
        if kind == "shown":
            await self._receipt(body, seq, at)
            return
        if at < self.last_stamp:
            raise ValueError
        self.last_stamp = at
        # Older observers use an unspecified pause for seeks too. Preserve
        # only a confirmed display at a stationary pause, never a queued line.
        # visible-cues.mjs emits pause with (0, 1, null). A hold is a
        # single transition out of live playback, never a new position.
        if kind == "resume" or (kind == "pause" and (
            self.paused or body.get("hold") is not True or body.get("cue") is not None
            or type(body.get("position")) not in (int, float) or body["position"] != 0
            or type(body.get("rate")) not in (int, float) or body["rate"] != 1
        )):
            self._forget()
        self.paused = kind == "pause"
        # Each read is scheduled independently of this loop. A late verdict
        # cannot be offered until the next fresh sample of the same playback.
        with llm_call_context("caption_review"):
            self.player.observe(body)
        if self.player.closed:
            raise ValueError
        if self.displayed is not None:
            shown, started = self.displayed
            if kind != "frame" or body.get("cue") or time.monotonic() - started > 3.2:
                self._end_display()
            elif self._rate != body["rate"] or not self.player.still_welcome():
                self._end_display()
                await self.send({"kind": "cancel", "seq": shown})
                return
        self._rate = body["rate"]
        if self._cancelling is not None:
            return
        if self.pending is None and not self.player.prepared:
            return
        item = self.player.read()
        if self.pending is not None:
            sent, earlier, started = self.pending
            if item is earlier and time.monotonic() - started <= 0.5:
                return
            self.pending = None
            self.player.discard(earlier, expired=item is earlier)
            await self.send({"kind": "cancel", "seq": sent})
            return
        if item is not None and self.player.claim(item):
            # A question can beat the new browser receipt to the host. No
            # earlier quip is a safe substitute, even if delivery then fails.
            self._forget()
            self.pending = seq, item, time.monotonic()
            self._watch_display()
            await self.send({"kind": "line", "seq": seq, "line": item.line})


async def _paired(socket, key):
    from .paired_channel import open_paired_channel

    return await open_paired_channel(socket, key)


def _control_current(manager, socket):
    if (not settings.browser_extension() or is_remote_backend_deployment() or is_behind_proxy()
            or not _local(socket)):
        return False
    return _same_controller(manager, socket)


def _same_controller(manager, socket):
    holder = terminal_control.current_viewing_controller(manager)
    return (
        holder is not None and holder.websocket is socket
        and shared_state.get_session_manager().get(manager.lanlan_name) is manager
    )


async def _notify(controller, *, request_id=None, **fields):
    if isinstance(request_id, str) and request_id:
        fields["request_id"] = request_id
    # A dedicated, unmirrored message. Never put a pairing into chat history.
    try:
        async with asyncio.timeout(1):
            await controller.send_json(WsEventType.BROWSER_PAIRING.frame(**fields))
    except (TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
        # The user can check pairing status after reopening their controller.
        return


class BrowserHost:
    """One observer and one rolling analysis allowance per desktop process."""

    def __init__(self, *, state_dir=None, pair=_paired):
        self.active = None
        self.budget = None
        self._pair = pair
        self._book = PairingBook(state_dir)

    def _revoke(self):
        if self.active:
            self.active.close()
        for manager in shared_state.get_session_manager().values():
            owner = getattr(manager, "_role_runtime", None)
            view = owner and owner.component("viewing")
            if view:
                view.stop_sharing()

    async def control(self, manager, socket, message):
        op = message.get("op")
        if op not in ("status", "begin", "cancel", "forget"):
            return
        request_id = message.get("request_id")
        if not _control_current(manager, socket):
            await _notify(socket, state="disabled", request_id=request_id)
            return
        try:
            status = await self._book.control(
                settings.browser_extension(), manager, socket, op, _control_current, self._revoke, request_id,
                pairing_id=message.get("pairing_id"),
            )
        except (OSError, ValueError, RuntimeError):
            status = {"state": "error"}
        if not _control_current(manager, socket):
            return
        await _notify(socket, request_id=request_id, **status)

    def depart(self, socket):
        self._book.depart(socket)
        if self.active and self.active.invitation.controller is socket:
            self.active.close()

    async def guide(self, manager, socket, request_id=None, *, attachment_id=None) -> bool:
        """Intercept only an unpaired /neko watch before chat submission."""
        if not settings.browser_extension():
            return False
        # Only a caption passed on to chat can still consume its photos.
        # A handover or cancellation during lookup abandons the caption too.
        forward = False
        try:
            if not _control_current(manager, socket):
                forward = _same_controller(manager, socket)
                return not forward
            try:
                info = await self._book.control(
                    settings.browser_extension(), manager, socket, "status", _control_current, self._revoke,
                )
            except (OSError, ValueError, RuntimeError):
                info = {"state": "error"}
            if not _control_current(manager, socket):
                forward = _same_controller(manager, socket)
                return not forward
            forward = info["state"] == "paired"
            if forward:
                return False
        finally:
            if not forward and attachment_id:
                discard = getattr(manager, "discard_text_attachments", None)
                if callable(discard):
                    discard(attachment_id)
        await _notify(socket, prompt=True, request_id=request_id, **info)
        return True

    async def _preview(self, channel, pair):
        invite = _target()
        if invite is None or self.active is not None or not resources.caption_limit():
            return None
        remaining = invite.expires - time.monotonic()
        if remaining <= 0:
            return None
        changed = invite.watch_selection()
        async with asyncio.timeout(1):
            await channel.send_json({
                "kind": "preview", "role": invite.role, "invitation": invite.identifier,
                "expiresIn": max(1, int(remaining * 1000)),
            })
        # End stale previews immediately when the invitation or pairing changes.
        reply = asyncio.create_task(_receive(channel, remaining))
        tasks = (reply, asyncio.create_task(invite.retired.wait()),
                 asyncio.create_task(pair.retired.wait()), asyncio.create_task(changed.wait()))
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if reply.cancelled() or pair.retired.is_set() or invite.retired.is_set() or changed.is_set():
            return None
        try:
            body = reply.result()
        except TimeoutError:
            return None
        if (body.keys() != {"kind", "invitation", "captions", "analysis"} or body["kind"] != "start"
                or body["captions"] is not True or body["analysis"] is not True
                or body["invitation"] != invite.identifier or self.active is not None
                or _target() is not invite):
            return None
        return invite

    async def serve(self, socket: WebSocket):
        view = None
        code = 1008
        try:
            if not paired_caption_extension(socket.scope):
                return
            pair = await self._book.candidate(settings.browser_extension(), _control_current)
            if pair is None or pair.retired.is_set():
                return
            await socket.accept()
            channel = await self._pair(socket, pair.key)
            if channel is None or not paired_caption_extension(socket.scope):
                return
            notify = await self._book.confirm(pair, _control_current)
            if notify:
                manager, controller, request_id = notify
                if _control_current(manager, controller):
                    await _notify(controller, state="paired", request_id=request_id, pairing_id=pair.pairing_id)
            if pair.retired.is_set():
                return
            invite = await self._preview(channel, pair)
            if pair.retired.is_set() or not paired_caption_extension(socket.scope):
                return
            if invite is None:
                async with asyncio.timeout(1):
                    await channel.send_json({"kind": "reselect"})
                return
            limit = resources.caption_limit()
            if not limit:
                return
            if self.budget is None:
                self.budget = ReadingBudget(limit)
            else:
                self.budget.limit = limit
            view = Viewing(socket, channel, invite, self.budget)
            view.view.accept_browser(view)
            self.active = view
            await view.start()
            code = 1000
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            if view is None or not view.closed:
                raise
            code = 1000
        except (TimeoutError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            # Reject timed-out or invalid frames with the default 1008 in finally.
            # Avoid echoing the exception: it may contain the subtitle itself.
            pass
        except Exception:
            # Configuration and provider failures can contain sensitive data.
            code = 1011
        finally:
            if view is not None:
                view.close()
                # A WebSocket close is also a write. Let a cancelled send
                # release the transport before the owner closes it.
                if view._cancelling is not None:
                    await asyncio.gather(view._cancelling, return_exceptions=True)
                    view._cancelling = None
                if self.active is view:
                    self.active = None
            try:
                async with asyncio.timeout(0.25):
                    await socket.close(code=code)
            except (TimeoutError, RuntimeError, WebSocketDisconnect, OSError):
                # A close frame is best-effort after releasing the viewer. The
                # tab may already be gone; never retry or mask caller cancellation.
                pass


browser_host = BrowserHost()
