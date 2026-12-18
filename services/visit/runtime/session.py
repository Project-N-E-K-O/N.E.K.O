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

"""The visit runtime: one :class:`VisitRuntime` per character out visiting or hosting (design §3.2, §3.6).

Lifecycle of one side (host and guest are symmetric except where noted):

1. :func:`start_visit` -- synchronous admission (route lock, persona gate,
   then the ``pending`` slot, then the remaining preconditions); the HTTP
   layer answers 202 right after it. The transport iframe is created by the
   page on ``visit_state_change{pending}``.
2. Capability gate ①② (``caps{stage:'preflight'}`` within
   ``VISIT_CAPS_PREFLIGHT_TIMEOUT_S``) → Servers credentials → takeover →
   ``credentials`` downlink → gate ③ (``caps{stage:'sdk'}`` within
   ``VISIT_CAPS_SDK_TIMEOUT_S``) → ``state{joined}`` (host: invite code out).
3. ``hello`` exchange and verification; the host's family accepts within
   ``VISIT_ACCEPT_TIMEOUT_S``; the only activation (isolated session, spool,
   ``VisitRoom``) runs before the host sends ``ready`` / after the guest got
   it; then ``started``.
4. Conversation (:mod:`.talk`) and the receive pipeline
   (:mod:`.receive`).
5. :meth:`VisitRuntime.request_finalize` flips the phase to ``ending``
   synchronously and runs the exit flow (§3.2.6 item 22): close the line in
   progress, close the data channel in the background (drain, ``leave``,
   resend window), hold callbacks, release the takeover, home-coming line,
   seal the upload, finalize the spool, digest / last summary in the
   background, debrief, hand the parked callbacks back.

The process host controls admission, creates the concrete transport session
and installs the callbacks used by this state machine.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from config.visit_settings import (
    VISIT_CAPS_PREFLIGHT_TIMEOUT_S,
    VISIT_CAPS_SDK_TIMEOUT_S,
    VISIT_CROP_DEFAULT,
    VISIT_ENDING_SOON_S,
    VISIT_IDLE_TIMEOUT_S,
    VISIT_MAX_DURATION_S,
    VISIT_MEMORY_DEFAULT,
    VISIT_PEER_MOTION_PER_S,
    VISIT_PEER_WORLD_PER_S,
    VISIT_SELF_RECONNECT_S,
    VISIT_SPOOL_DIRNAME,
    VISIT_TIME_UP_WRAP_UP_S,
    VISIT_VIDEO_TIER_DEFAULT,
    VISIT_VOICE_DEFAULT,
)
from services.visit import credentials as cr
from services.visit import inbox_handoff
from services.visit.line_speaker import SpeechRouter, VoiceState
from services.visit.local_context import protected_display_names, protected_live_display_names
from services.visit.runtime_common import (
    EXPLICIT_VENDOR_LEAVES,
    KICKED_VENDOR_REASONS,
    PHASE_ACTIVE,
    PHASE_AWAITING,
    PHASE_ENDED,
    PHASE_ENDING,
    PHASE_INVITE_READY,
    PHASE_JOINING,
    PHASE_PENDING,
    side_prefix,
)
from services.visit.sanitize import sanitize_display_name
from services.visit.transcript_upload import UploadJournal
from utils.takeover_lease import (
    LeasePhase,
    TakeoverKind,
    TakeoverLease,
    bind_session_manager_takeover_lease,
    bind_takeover_token_to_lease,
    get_takeover_lease_registry,
)
from utils.visit_wire import VISIT_CAT_SCENE_VERSION

from .finalize import FinalizeMixin
from .history import SIDE_RANK
from .ports import RuntimeDeps, VisitHost, logger, process, timeouts, transport
from .receive import PeerInfo, ReceiveMixin
from .room import VisitRoom
from .scene import CatSceneMixin
from .talk import TalkMixin

_PUMP_IDLE_S = 0.25
_RENEW_RETRY_BASE_S = 5.0
_RENEW_RETRY_MAX_S = 60.0
_VOICE_STATUS_THROTTLE_S = 5.0
_CAT_ASSET_IDS = frozenset({"dev_neko", "yui_neko"})


class VisitRuntime(ReceiveMixin, TalkMixin, CatSceneMixin, FinalizeMixin):
    """One side of one visit (see the module docstring)."""

    def __init__(
        self,
        *,
        lanlan_name: str,
        side: str,
        visit_id: str,
        host: VisitHost,
        character_uid: str,
        persona_text: str,
        crop: str = VISIT_CROP_DEFAULT,
        cat_asset: str = "dev_neko",
        invite_code: Optional[str] = None,
        target_user_id: Optional[str] = None,
        direct: bool = False,
        cat_scene: bool = False,
        deps: Optional[RuntimeDeps] = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.lanlan_name = lanlan_name
        self.side = side
        self.peer_side = "guest" if side == "host" else "host"
        self.visit_id = visit_id
        self.host = host
        self.character_uid = character_uid
        self.persona_text = persona_text
        self.crop = crop if crop in ("upper", "full") else VISIT_CROP_DEFAULT
        self.cat_asset = cat_asset if cat_asset in _CAT_ASSET_IDS else "dev_neko"
        self.invite_code = invite_code
        self.target_user_id = target_user_id
        self.direct = direct
        self.visit_mode = "cat" if cat_scene is True else "model"
        self.deps = deps or process().defaults()
        self.clock = clock
        self.wall = wall
        self.config_dir = Path(self.deps.config_dir())
        self.spool_dir = self.config_dir / VISIT_SPOOL_DIRNAME

        now = clock()
        self.created_at = now
        self.phase = PHASE_PENDING
        self.slot: dict = {}
        self.takeover_lease: Optional[TakeoverLease] = None
        self.liveness = transport().new_liveness(side, now)
        # Waiting deadlines start by side only after joined; beforehand use capability/room-entry timers only.
        self.liveness.wait_deadline = math.inf
        self.outbox = transport().new_outbox(visit_id, side, clock=clock, spool_dir=self.spool_dir)
        self.sequencer = transport().new_sequencer(on_early=self._on_early_wrap_up,
                                        peer_ln_prefix=side_prefix(self.peer_side))
        self.limiter = transport().new_limiter(clock=clock)
        self.journal = UploadJournal(self.config_dir, visit_id)
        self.speech_router = SpeechRouter()
        self.transport = transport().new_session(self)
        self.room = None
        self.spool = None
        self.session = None
        # Freeze the mode before room entry: the journal normally opens before
        # peer hello negotiation, while a cat visit must never create one.
        self.cat_scene_requested = bool(process().cat_scene_enabled() and cat_scene is True)
        if not self.cat_scene_requested:
            self.visit_mode = "model"
        self.cat_scene_active = False
        # Each side is authoritative only for its own cat. Motion samples are
        # latest-wins; reliable commits are the sole pose recovery boundary.
        self._cat_pose_cursor: dict[str, tuple[int, int]] = {"self": (0, 0), "peer": (0, 0)}
        self._cat_pose_committed_motion: dict[str, int] = {"self": 0, "peer": 0}
        self._cat_pose_commits: dict[str, dict] = {}
        self._cat_pose_sample_bucket = transport().new_bucket(
            VISIT_PEER_MOTION_PER_S, 4, now,
        )
        # The host renderer is the sole shared-world calculator. Guest input
        # crosses separately from the host's latest-wins frames and commits.
        self._cat_world_intent_cursor = {"self": 0, "peer": 0}
        self._cat_world_cursor = 0
        self._cat_world_commit: Optional[dict] = None
        self._cat_world_pointer_bucket = transport().new_bucket(VISIT_PEER_WORLD_PER_S, 4, now)
        self._cat_world_frame_bucket = transport().new_bucket(VISIT_PEER_WORLD_PER_S, 4, now)
        self.voice = VoiceState(enabled=VISIT_VOICE_DEFAULT)
        self.memory_enabled: Optional[bool] = None
        self.lang: Optional[str] = None
        self.family_names: tuple[str, ...] = ()
        self.char_names: tuple[str, ...] = ()

        # Credentials and capability gates.
        self.grant: Optional[cr.VisitGrant] = None
        # Admission clear/block-cache checks use a community account; issued credentials must belong to it.
        self.admitted_account: Optional[str] = None
        # Admission account_epoch must remain current before credential acquisition.
        self.admitted_epoch: Optional[int] = None
        self._livekit_codec: Optional[str] = None
        self._creds_task: Optional[asyncio.Task] = None
        self.preflight_ok: Optional[bool] = None
        self.video_ok = False
        self.codecs: list[str] = []
        self._preflight_deadline: Optional[float] = now + VISIT_CAPS_PREFLIGHT_TIMEOUT_S
        self._sdk_deadline: Optional[float] = None
        self._join_deadline: Optional[float] = None
        self.joined = False
        self.peer_present = False
        self._hello_sent = False
        self.peer: Optional[PeerInfo] = None
        self._accept_deadline: Optional[float] = None
        self.accepted: Optional[bool] = None
        self.activated = False
        self._activation: Optional[asyncio.Task] = None
        self.ready_exchanged = False
        self.started_at_mono: Optional[float] = None
        self.started_at_wall: Optional[float] = None
        self._time_up_sent = False
        self._ending_soon_sent = False
        self._invite_frame: Optional[dict] = None
        self._last_hidden_sent: Optional[bool] = None
        self.last_text_at: Optional[float] = None
        self.local_hidden = False
        self.ladder = 0
        self.stats: dict = {}
        self.reconnects = 0
        self.pre_room_anomalies = 0
        self._last_voice_status = -math.inf

        # Takeover and callbacks.
        self.takeover_token: Any = None
        self.hold_token: Any = None
        self.inbox = process().make_inbox()

        # Tasks.
        self._kick_event = asyncio.Event()
        self._pump_task: Optional[asyncio.Task] = None
        self._pump_stop = False
        self._ended_sending: Optional[asyncio.Future] = None
        self._memory_off_unsaved = False
        self._state_writing: Optional[asyncio.Future] = None  # State write still running after activation cancellation; finalization awaits completion first.
        self._renew_task: Optional[asyncio.Task] = None
        self._audio_gate: Optional[bool] = None
        """Servers' ``publish.audio`` latched for this visit (OD-15 v4): the first issue decides, a renewal can only
        turn it off (emergency stop, never back on); ``None`` until the first credentials."""
        self._renew_failures = 0
        self._renew_retry_at: Optional[float] = None
        self._exit_task: Optional[asyncio.Task] = None
        self._tasks: set[asyncio.Task] = set()

        # Finalization.
        self.finalize_reason: Optional[str] = None
        self.peer_reason: Optional[str] = None
        self.status_code: Optional[str] = None
        self.status_details: dict = {}
        self._status_published = False
        self.finalize_at: Optional[float] = None
        self._was_phase = PHASE_PENDING
        self.ended_at_mono: Optional[float] = None
        self.handoff: Optional[inbox_handoff.InboxHandoff] = None
        self.done_received = False
        self.sealed_doc: Optional[dict] = None
        self._sealing: Optional[asyncio.Future] = None
        self._spool_finalized = False
        self._files_deferred = False
        self._deferred_files_done = False
        self._files_gen: Optional[int] = None
        self.spool_lines = 0
        self._terminated = False
        self._ended_published = False
        self._room_cancel_sent = False
        self._room_cancel_task: Optional[asyncio.Task] = None
        self._room_cancel_at = 0.0
        self._handback_started = False
        self._files_done = False
        self._shutdown_started = False
        self._closing_task: Optional[asyncio.Task] = None
        self._journal_opening: Optional[asyncio.Task] = None
        self._journal_backlog: list[dict] = []
        self._journal_started_at: Optional[float] = None
        self._sdk_ok = False
        self._pending_join: Optional[dict] = None
        self._page_gen = 0
        self._first_join_gen: Optional[int] = None

        self._init_rx()
        self._init_talk()

    # -- Small helpers --

    def spawn(self, coro: Awaitable[Any], *, name: str = "") -> asyncio.Task:
        """A task owned by this runtime (cancelled when the runtime is torn down)."""
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("visit %s: background step failed: %r", self.visit_id[:6], task.exception())

    def kick(self) -> None:
        """Wake the pump (an outbox item is waiting or a state changed)."""
        self._kick_event.set()

    @property
    def creds(self) -> Optional[cr.VisitCredentials]:
        return self.grant.current if self.grant is not None else None

    @property
    def finalizing(self) -> bool:
        return self._exit_task is not None or self._terminated

    def _release_turn_wrap_up(self) -> None:
        release = getattr(self.host, "release_turn_wrap_up", None)
        if callable(release):
            try:
                release()
            except Exception as exc:  # noqa: BLE001
                logger.warning("visit %s: turn wrap-up not released: %s", self.visit_id[:6], type(exc).__name__)

    def _keep_background(self, task: asyncio.Future) -> None:
        process().keep_detached(task)

    def _set_phase(self, phase: str) -> None:
        self.phase = phase
        self.slot["phase"] = phase
        if (
            self.takeover_lease is not None
            and self.takeover_lease.phase is LeasePhase.RESERVED
            and phase not in (PHASE_PENDING, PHASE_ENDING, PHASE_ENDED)
        ):
            self.takeover_lease.activate()

    async def _send_after_display(self, display: asyncio.Future, payload: dict) -> None:
        await asyncio.wait([display], timeout=timeouts().ended_after_display())
        if not display.done():
            # Previous write exceeded its deadline: still send best effort; stuck finalizing UI is worse than occasional concurrent writes.
            logger.warning("visit %s: display write never retired; sending ended anyway", self.visit_id[:6])
        try:
            sent = await self.host.send_frame(payload)
            if not sent:
                logger.warning("visit %s: ended not sent: display channel unavailable", self.visit_id[:6])
        except Exception as exc:  # noqa: BLE001
            logger.warning("visit %s: ended not sent: %s", self.visit_id[:6], type(exc).__name__)

    async def _status_after(self, previous: asyncio.Future, code: str, details: dict) -> None:
        await asyncio.wait([previous])  # previous has its own deadline.
        try:
            await self.host.send_status(code, details)
        except Exception as exc:  # noqa: BLE001
            logger.warning("visit %s: status not sent: %s", self.visit_id[:6], type(exc).__name__)

    async def push(self, action: str, **fields: Any) -> None:
        """``visit_state_change{action}`` to the display socket (§4.5).

        Through the ordered display queue, like every other frame of the
        visit: a backpressured earlier phase can never land after a later
        one. ``ended`` alone is written directly, once the queue has been
        sent or retired (``_exit_steps``); after it the queue takes nothing.
        """
        payload = {"type": "visit_state_change", "action": action, "side": self.side,
                   "visit_mode": self.visit_mode,
                   "visit_id": self.visit_id, "ts": self.wall()}
        payload.update({k: v for k, v in fields.items() if v is not None})
        if action == PHASE_ENDED:
            display = self._display_task
            if display is not None and not display.done():
                # Display write exceeded deadline: queue ended after it in background with bounds, never writing concurrently or arriving first.
                ended = self._ended_sending = asyncio.ensure_future(self._send_after_display(display, payload))
                self._keep_background(ended)
                return
            sent = await self.host.send_frame(payload)
            if not sent:
                logger.warning("visit %s: ended not sent: display channel unavailable", self.visit_id[:6])
            return
        self._post_display(payload)

    async def status(self, code: str, **details: Any) -> bool:
        details = {"visit_id": self.visit_id, **{k: v for k, v in details.items() if v is not None}}
        ended = self._ended_sending
        if ended is not None and not ended.done():
            # ended still waits behind blocked display writes; queue this status afterward without overtaking/concurrent writes.
            self._keep_background(asyncio.ensure_future(self._status_after(ended, code, details)))
            return False
        return await self.host.send_status(code, details)

    async def _publish_final_status(self) -> None:
        """Publish one terminal banner, retrying during final teardown if an early send fails."""
        if self.status_code is None or self._status_published:
            return
        ended = self._ended_sending
        if ended is not None and not ended.done():
            # ended has its own bounded retirement deadline. Wait for it here so
            # the delivery result below is authoritative rather than merely queued.
            await asyncio.wait([ended])
        try:
            delivered = await self.status(
                self.status_code,
                reason=self.status_details.get("reason"),
                retry_after_s=self.status_details.get("retry_after_s"),
            )
        except Exception as exc:  # noqa: BLE001 - Cleanup must continue; the late call below retries once.
            logger.warning("visit %s: status not sent: %s", self.visit_id[:6], type(exc).__name__)
            return
        if not delivered:
            # Active visits reach this boundary only once.  Give a transient
            # disconnect/backpressure failure one bounded chance to recover.
            await asyncio.sleep(0)
            try:
                delivered = await self.status(
                    self.status_code,
                    reason=self.status_details.get("reason"),
                    retry_after_s=self.status_details.get("retry_after_s"),
                )
            except Exception as exc:  # noqa: BLE001 - Cleanup must continue.
                logger.warning("visit %s: status retry failed: %s", self.visit_id[:6], type(exc).__name__)
                return
        if delivered:
            self._status_published = True

    # -- Startup --

    def start(self) -> None:
        """Register the runtime and its transport; the page builds the iframe on ``pending``."""
        process().register(self)
        transport().register(self.transport)
        self._pump_task = asyncio.ensure_future(self._pump_loop())
        self.spawn(self.push(
            PHASE_PENDING,
            transport=None,
            target_user_id=self.target_user_id if self.direct else None,
        ))

    # -- Capability gates and credentials --

    async def on_preflight(self, caps: dict) -> None:
        """``caps{stage:'preflight'}``: ``preflight_ok:false`` ends the visit without contacting Servers."""
        if self.finalizing:
            return
        ok = caps.get("preflight_ok") is True
        if self.preflight_ok is None:
            self.preflight_ok = ok
            self._preflight_deadline = None
        if not ok:
            self.request_finalize("unsupported", status_details={"reason": caps.get("reason")})

    async def issue_credentials(self) -> Optional[dict]:
        """First ``credentials`` of a transport connection (first issue, or page re-entry)."""
        if self.finalizing:
            return None
        gen = self._page_gen  # Connection replaced/disconnected meanwhile: never impose its deadline on new connections, which request credentials themselves.
        if self.grant is None:
            if self._creds_task is None:
                self._creds_task = asyncio.ensure_future(self._obtain_credentials())
            task = self._creds_task
            # Await without cancelling underlying work so page reconnects can retry; shutdown cancellation means no credentials acquired.
            await asyncio.wait([task])
            if task.cancelled():
                return None
            if task.exception() is not None:
                # Noncontract local errors, e.g. main-chat interruption adapters failing, prevent startup; finalize busy like interruption failure,
                # releasing routes without throwing into transport callbacks or leaving failed tasks retried forever on reconnect.
                logger.warning("visit %s: credential setup failed: %r", self.visit_id[:6], task.exception())
                self.request_finalize("busy")
                return None
            if not task.result() or self.finalizing or gen != self._page_gen:
                return None
            self._sdk_deadline = self.clock() + VISIT_CAPS_SDK_TIMEOUT_S
        else:
            creds = self.grant.current
            if creds.ticket_expired(wall_now=self.wall()):
                self.request_finalize("relay_lost")
                return None
            try:
                await self.grant.ensure_fresh()
            except cr.VisitRoomEnded:
                self.request_finalize("kicked")
                return None
            except cr.VisitServersError as exc:
                # Failed renewal retains existing credentials, still valid for room reentry until expiry.
                logger.warning("visit %s: vendor grant renewal failed (%s)", self.visit_id[:6], exc.code)
            if self.finalizing or gen != self._page_gen:
                return None
            now = self.clock()
            remaining = (self.liveness.page_reload_deadline() or math.inf) - now
            self._sdk_deadline = now + max(0.0, min(VISIT_CAPS_SDK_TIMEOUT_S, remaining))
        return self._credentials_message(refresh=False)

    def _codec(self) -> str:
        creds = self.creds
        if creds is not None and creds.transport == "trtc":
            return "h264"
        if self._livekit_codec is None:
            # Prior software-encoding overload affects this next visit only; consume marker once and preserve choice across renewal/reconnect.
            self._livekit_codec = transport().take_codec()
        return self._livekit_codec

    def _credentials_message(self, *, refresh: bool) -> dict:
        creds = self.grant.current  # type: ignore[union-attr]
        peer_vid = self.peer.vid if self.peer is not None else None
        audio = False if self.cat_scene_requested else self._voice_gate()
        return transport().credentials_message(creds, side=self.side, crop=self.crop, codec=self._codec(),
                                         peer_vid=peer_vid, refresh=refresh, audio=audio)

    def _voice_gate(self) -> bool:
        """Servers' voice gate for this visit, latched (OD-15 v4).

        The first credentials decide. A renewal answering ``publish.audio``
        anything but true while it was on is Servers' emergency stop: the
        gate stays off for the rest of the visit and a fresh ``media``
        snapshot stops sending and playing voice at once. Off to on is
        ignored (it takes effect next visit).
        """
        creds = self.creds
        if creds is None:
            return False
        on = creds.audio is True
        if self._audio_gate is None:
            self._audio_gate = on
        elif self._audio_gate and not on:
            self._audio_gate = False
            logger.info("visit %s: Servers turned the voice tracks off", self.visit_id[:6])
            if self.ready_exchanged:
                self.spawn(self.send_media(), name="voice-revoked")
        return bool(self._audio_gate)

    async def _obtain_credentials(self) -> bool:
        """Main turn interrupt → Servers credentials → takeover (§3.2.1 steps 4–6)."""
        # Both sides interrupt ongoing ordinary-text generation first; takeover suppresses output without stopping offline generation.
        if not await self.host.interrupt_main_turn(timeouts().interrupt()):
            self.request_finalize("busy")
            return False
        if self.finalizing:
            # Visit ended while awaiting main-chat turns: never acquire irreversible guest credentials consuming invitations/quota.
            return False
        if self.admitted_epoch is not None and process().account_epoch() != self.admitted_epoch:
            # Logout/account changes after admission or in progress must end before irreversible credential redemption.
            # Check synchronously and request immediately. Later account changes finalize this visit before mutating local sessions,
            # so this request still uses its admitted account.
            self.request_finalize("busy")
            return False
        # No yield since generation checks; later account changes await this request before changing local sessions.
        # Pin admitted accounts: credential clients send nothing if their session snapshot already changed accounts, preventing wrong-account redemption.
        request = asyncio.ensure_future(self.deps.fetch_credentials(
            role=self.side, visit_id=self.visit_id, char_tag=self.character_uid,
            tier=VISIT_VIDEO_TIER_DEFAULT, display_name=self.lanlan_name,
            invite_code=self.invite_code if self.side == "guest" else None,
            target_user_id=self.target_user_id if self.side == "host" else None,
            direct=self.direct,
            expect_account=self.admitted_account,
        ))
        process().track_credentials(request)
        try:
            creds = await request
        except cr.VisitServersError as exc:
            self._finalize_for_servers_error(exc)
            return False
        except Exception as exc:  # noqa: BLE001 - Noncontract failures count as Servers unreachable.
            logger.warning("visit %s: credentials failed: %s", self.visit_id[:6], type(exc).__name__)
            self.request_finalize("servers_unreachable")
            return False
        self.grant = transport().new_grant(
            creds,
            display_name=self.lanlan_name,
            invite_code=self.invite_code if self.side == "guest" else None,
            target_user_id=self.target_user_id if self.side == "host" else None,
            direct=self.direct,
        )
        try:
            # Bound local file-lock/disk accounting so pending visits cannot hold routing forever.
            await asyncio.wait_for(self.deps.record_account(creds.account, creds.visit_uid), timeouts().account_record())
        except Exception as exc:  # noqa: BLE001 - Failed mappings do not block issued/quota-charged visits; backfill asynchronously.
            logger.warning("visit %s: account mapping not recorded: %r", self.visit_id[:6], exc)
            # Transcript/report uploads use this account mapping; retry indefinitely, leaving uploads queued until persistence succeeds.
            process().detach(process().retry_record(self.deps, creds.account, creds.visit_uid, self.visit_id))
        if self.admitted_account is not None and creds.account != self.admitted_account:
            # Account changed since admission clear/block checks: reject credentials and cancel host rooms.
            logger.warning("visit %s: community account changed before credentials", self.visit_id[:6])
            self.request_finalize("busy")
            self._cancel_room_once()
            return False
        if self.side == "host" and not self.direct and not creds.invite_code:
            logger.warning("visit %s: host credentials without an invite code", self.visit_id[:6])
            self.request_finalize("servers_unreachable")
            return False
        if self.finalizing:
            # Visit ended while waiting for Servers; finalization may already have passed cancellation, so attempt once here too.
            self._cancel_room_once()
            return False
        try:
            self.takeover_token = self.host.acquire_takeover(self._voice_dispatcher, self.inbox.accept)
        except Exception as exc:  # noqa: BLE001 - Another route acquired first: finalize busy.
            logger.warning("visit %s: takeover refused: %s", self.visit_id[:6], type(exc).__name__)
            self.request_finalize("busy")
            return False
        if not self._bind_takeover_lease(self.takeover_token):
            logger.warning("visit %s: takeover lease already terminated during bind", self.visit_id[:6])
            self.request_finalize("busy")
            return False
        try:
            # Bound waiting when pages refuse; takeover already exists but capability deadlines are not yet installed.
            await asyncio.wait_for(self.host.interrupt_ordinary_speech(), timeouts().interrupt())
        except Exception as exc:  # noqa: BLE001 - Cannot interrupt ordinary speech: release takeover and finalize busy.
            logger.warning("visit %s: ordinary speech not interrupted: %s", self.visit_id[:6], type(exc).__name__)
            self.request_finalize("busy")
            return False
        return True

    def _bind_takeover_lease(self, token: Any) -> bool:
        """Bind ``token`` to ``self.takeover_lease`` so abnormal lease end unmutes outside the lock."""
        if self.takeover_lease is None and self.slot:
            candidate = get_takeover_lease_registry().get_exclusive_lease(
                self.lanlan_name, kind=TakeoverKind.VISIT
            )
            if candidate is not None and candidate.payload.get("state") is self.slot:
                self.takeover_lease = candidate
        lease = self.takeover_lease
        if lease is None or token is None:
            return True

        def _on_released(tok: Any = token) -> None:
            if self.takeover_token is tok:
                self.takeover_token = None

        def _is_current(tok: Any = token) -> bool:
            return self.takeover_token is tok

        mgr = getattr(self.host, "_mgr", None)
        if mgr is not None and callable(getattr(mgr, "release_takeover", None)):
            bound = bind_session_manager_takeover_lease(
                mgr,
                token,
                lease,
                is_token_current=_is_current,
                on_released=_on_released,
            )
        else:
            bound = bind_takeover_token_to_lease(
                lease,
                token,
                release_token=self.host.release_takeover,
                is_token_current=_is_current,
                on_released=_on_released,
            )
        if bound and lease.phase is LeasePhase.RESERVED:
            lease.activate()
        return bound

    def _finalize_for_servers_error(self, exc: cr.VisitServersError) -> None:
        details: dict = {}
        if exc.retry_after_s is not None:
            details["retry_after_s"] = exc.retry_after_s
        if isinstance(exc, cr.VisitRoomEnded):
            self.request_finalize("kicked")
            return
        if isinstance(exc, cr.VisitAccountChanged):
            self.request_finalize("busy")
            return
        if isinstance(exc, cr.VisitLoginRequired):
            reason = "login_required"
        elif isinstance(exc, cr.VisitBanned):
            reason = "banned"
        elif isinstance(exc, cr.VisitQuotaExceeded):
            reason = "quota_exceeded"
        elif isinstance(exc, cr.VisitConcurrencyLimit):
            reason = "concurrency_limit"
        elif isinstance(exc, cr.VisitTierNotEntitled):
            reason = "tier_not_entitled"
        elif isinstance(exc, cr.VisitCrossRegionUnsupported):
            reason = "cross_region_unsupported"
        elif isinstance(exc, cr.VisitInviteInvalid):
            # Valid at preview but now within 60s of expiry: report expired invitation.
            reason = "invite_expired" if exc.reason == "invite_expiring" else "invite_invalid"
            details["reason"] = exc.reason
        else:
            reason = "servers_unreachable"
        self.request_finalize(reason, status_details=details)

    def on_page_gone(self) -> None:
        """The transport socket that was setting up the room is gone (dropped or replaced).

        Its deferred ``joined`` report is void (the new socket must enter and
        report itself), and the per-connection setup deadlines (preflight /
        SDK gate / join) stop: until the new socket gets its credentials the
        page-reload deadline of the liveness is the only clock.
        """
        self._pending_join = None
        self._preflight_deadline = None
        self._sdk_deadline = None
        self._join_deadline = None
        self._sdk_ok = False  # Capability gate 3 is per connection; new connections report independently.
        self._page_gen += 1

    async def on_sdk_caps(self, caps: dict) -> None:
        """Gate ③: ``transport_ok:false`` ends the visit (Servers already counted one issue)."""
        if self.finalizing:
            return
        self._sdk_deadline = None
        if caps.get("transport_ok") is not True:
            self.request_finalize("unsupported", status_details={"reason": caps.get("reason")})
            return
        self.video_ok = caps.get("video_ok") is True
        self.codecs = list(caps.get("codecs") or [])
        self._sdk_ok = True
        if self._pending_join is not None and not self.joined:
            # Do not consume while old first-join work remains joined; retain for retry when it invalidates.
            pending, self._pending_join = self._pending_join, None
            await self.on_transport_state(pending)
            return
        if not self.joined and self._join_deadline is None:
            # Capability success is not room-entry success: no joined within 25s ends relay_lost without issuing invitations.
            self._join_deadline = self.clock() + VISIT_SELF_RECONNECT_S

    # ── transport state ─────────────────────────────────────────────

    async def on_transport_state(self, msg: dict) -> None:
        """Vendor connection report of the iframe (§4.3 ``state``)."""
        if self.finalizing:
            return
        now = self.clock()
        state = msg.get("state")
        if isinstance(msg.get("hidden"), bool):
            self.local_hidden = msg["hidden"]
            self._announce_view()
        if state not in ("joined", "connected"):
            # Later disconnect/error/kick invalidates remembered joins; capability success must not treat them still present.
            self._pending_join = None
        if state in ("joined", "connected"):
            reconnected = self.liveness.self_disconnected_at is not None
            self.liveness.on_self_connected(now)
            self.outbox.resume(now, reason=transport().pause_self_reconnect)
            if self._first_join_gen is not None and self._first_join_gen != self._page_gen:
                # Old first-join header writes continue after connection loss; record new joins and process after old work ends.
                self._pending_join = dict(msg)
                return
            if not self.joined:
                if self.creds is not None and not self._sdk_ok:
                    # joined may precede gate 3 and occurs once per iframe entry; retain and replay after gate success.
                    self._pending_join = dict(msg)
                    return
                # First-join header/generation/phase accounting is runtime-owned protected work that finishes despite cancelled receive handlers,
                # or _first_join_gen sticks on old generations and reconnect joins remain in _pending_join forever.
                joining = self.spawn(self._on_first_join(now), name="first_join")
                await asyncio.shield(joining)
            elif reconnected:
                # SDK reconnect success resends hello/current-media snapshots; manual room reentry lost iframe publication/subscription.
                self.outbox.resend_hello(now)
                self.spawn(self.send_media())
        elif state in ("reconnecting", "left"):
            # left means iframe left the vendor room, normally only during stop/finalization, already returned above.
            # Transport then closes; otherwise bounded local reconnect pauses deadlines, allowing return within grace,
            # or later transport disconnection enters page-reload grace. Without either, end relay_lost rather than holding routes forever.
            if self.liveness.self_disconnected_at is None:
                self.reconnects += 1
            self.liveness.on_self_disconnected(now)
            self.outbox.pause(now, reason=transport().pause_self_reconnect)
            self.spawn(self.push("reconnecting"))
        elif state == "kicked":
            if msg.get("vendor_reason") in KICKED_VENDOR_REASONS:
                self.request_finalize("kicked")
                return
        elif state == "error" and not self.joined:
            self.request_finalize("relay_lost", status_details={"reason": msg.get("error_code")})
            return
        present = msg.get("peer_present")
        if isinstance(present, bool) and self.joined:
            self._on_peer_presence(present, msg.get("vendor_reason"), now)
        self.kick()

    async def _on_first_join(self, now: float) -> None:
        creds = self.creds
        if creds is None or not self._sdk_ok or self.finalizing:
            # Ignore joins before credential delivery/gate 3; perform initial-join work on actual entry later.
            return
        self.joined = True
        gen = self._first_join_gen = self._page_gen
        # On entry, write upload headers before lines/usage/errors. Use an independent task;
        # finalization/shutdown await it before sealing, preventing empty-noop archival. Write once,
        # reusing across replacement connections' first joins.
        opening = None if self.cat_scene_requested else self._start_journal()
        # Bound upload-header writes so blocked disks cannot hang receives while room-entry deadlines expire as relay_lost.
        if opening is not None:
            await asyncio.wait([opening], timeout=timeouts().journal_open())
        self._first_join_gen = None
        if opening is not None and not opening.done():
            logger.warning("visit %s: upload journal still opening, buffering its lines", self.visit_id[:6])
        if (opening is not None and opening.done() and not opening.cancelled()
                and opening.exception() is not None):
            # Failed upload journals lose one transcript copy, not visit operation.
            logger.warning("visit %s: upload journal not opened: %s", self.visit_id[:6],
                           type(opening.exception()).__name__)
        if self.finalizing:
            # Visit ended during header write: never return phase to waiting.
            return
        self._join_deadline = None
        if gen != self._page_gen:
            # Joining connection vanished/replaced during header writing: invalidate its join and process new-connection reports afterward.
            self.joined = False
            pending, self._pending_join = self._pending_join, None
            if pending is not None:
                await self.on_transport_state(pending)
            elif self._sdk_ok and self._join_deadline is None:
                # New connection passed gate 3 while joined was still true, without its own joined report: install entry deadline,
                # ending relay_lost if no join arrives rather than waiting forever.
                self._join_deadline = self.clock() + VISIT_SELF_RECONNECT_S
            return
        if self.peer is not None:
            # Peer hello arrived earlier, verified, and entered reception waiting; verification owns phase/deadline, never reset them.
            return
        now = self.clock()  # Header write awaited; start waiting deadlines now.
        if self.side == "host":
            # Hosts await guests under invitation expiry only; observed peer entry extends through liveness.
            from config.visit_settings import VISIT_INVITE_WAIT_S

            self.liveness.wait_deadline = now + VISIT_INVITE_WAIT_S
            self._set_phase(PHASE_INVITE_READY)
            invite_frame = {
                "invite_expires_at": creds.invite_expires_at,
                "transport": creds.transport,
            }
            if not self.direct:
                invite_frame["invite_code"] = creds.invite_code
            else:
                invite_frame["target_user_id"] = self.target_user_id
            await self.push(PHASE_INVITE_READY, **invite_frame)
        else:
            from config.visit_settings import VISIT_PEER_LOST_S

            self.liveness.wait_deadline = now + VISIT_PEER_LOST_S
            self._set_phase(PHASE_JOINING)
            await self.push(PHASE_JOINING, transport=creds.transport, cross_region=creds.cross_region)

    def _start_journal(self) -> asyncio.Future:
        """Start writing the upload header (once); later calls return the same task."""
        opening = self._journal_opening
        if opening is None:
            creds = self.creds
            # Peer hello/speech preceded our joined report; backlog lines are earlier than now. Start no later than earliest speech,
            # preserving ts>=started_at and backfill ended_at>=start when using final records.
            # Consider lines only: prejoin usage/errors never extend start backward or inflate duration with idle setup time.
            started_at = min([self.wall()] + [float(r["ts"]) for r in self._journal_backlog
                                              if r.get("kind") == "line" and isinstance(r.get("ts"), (int, float))
                                              and not isinstance(r.get("ts"), bool)])
            self._journal_started_at = started_at
            opening = self._journal_opening = asyncio.ensure_future(self.journal.open(
                role=self.side, own_visit_uid=creds.visit_uid, own_char_uid=self.character_uid,
                transport=creds.transport, started_at=started_at, app_version=cr._app_version(),
            ))
            # After header persistence, immediately backfill waiting lines/usage/errors; is_open=False after failure makes this noop.
            opening.add_done_callback(lambda _t: self._flush_journal_backlog())
        return opening

    async def _settle_delivering(self, timeout: float) -> None:
        # Both finalization paths set _rx_closed first, stopping queued on_recv handlers before new batches cross archival
        # boundaries. Wait only preboundary accepted batches here. Loop for calls while receiving remains open,
        # when queued handlers can wake first and synchronously hand off new batches beyond a one-time snapshot.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self._delivering is not None and not self._delivering.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            await asyncio.wait([self._delivering], timeout=remaining)

    def _start_journal_for_backlog(self) -> None:
        # Peer hello was verified and speech began, but no local joined report arrived before finalization, leaving lines only
        # in backlog. Start headers now, then seal normally; shutdown abandons for startup backfill as usual.
        if (self._journal_opening is None and self.creds is not None and not self.journal.sealed
                and any(r.get("kind") == "line" for r in self._journal_backlog)):
            self._start_journal()

    def _on_peer_presence(self, present: bool, vendor_reason: Any, now: float) -> None:
        if present:
            if not self.peer_present:
                self.peer_present = True
                if self.liveness.peer_departed_at is not None or self.peer is not None:
                    # Reentry after explicit leave/timeout confirms peer presence afresh; heartbeat starts now.
                    self.liveness.on_peer_vendor_rejoined(now)
                self.liveness.on_peer_entered(now)
                self.outbox.resume(now, reason=transport().pause_peer_away)
                self.outbox.resume(now, reason=transport().pause_peer_absent)
                self._send_hello(now)
            return
        if not self.peer_present:
            return
        self.peer_present = False
        if str(vendor_reason) in EXPLICIT_VENDOR_LEAVES:
            # Tentative departure: 35s reentry grace pauses heartbeat-death detection and delivery timers.
            self.liveness.on_peer_vendor_left(now)
            self.outbox.pause(now, reason=transport().pause_peer_away)
        else:
            self.liveness.on_peer_vendor_timeout(now)

    def _send_hello(self, now: float) -> None:
        if self._hello_sent:
            self.outbox.resend_hello(now)
            return
        creds = self.creds
        if creds is None:
            return
        self._hello_sent = True
        caps = {"video": bool(self.video_ok), "tier": creds.tier, "proto": 1,
                "app_version": cr._app_version()[:16], "crop": self.crop}
        if self.cat_scene_requested:
            caps.update({"video": False, "cat_scene": VISIT_CAT_SCENE_VERSION, "cat_asset": self.cat_asset})
        self.outbox.send({
            "t": "hello", "v": 1, "ticket": creds.identity_ticket,
            "caps": caps,
            "lang": (self.lang_tag() or "und")[:16], "jti_reuse": False,
        }, now=now)

    def _announce_view(self) -> None:
        """Data-channel ``state{hidden, crop, tier}`` when this side's visibility changed (lossy, 1 Hz at most)."""
        if self.cat_scene_active:
            # Cat visits have no remote camera view.  Keeping this legacy
            # visibility/crop traffic would only couple the action runtime to
            # a media state that cannot affect its presentation.
            return
        creds = self.creds
        if self.peer is None or creds is None or self._last_hidden_sent == self.local_hidden:
            return
        self._last_hidden_sent = self.local_hidden
        try:
            self.outbox.send({"t": "state", "v": 1, "hidden": bool(self.local_hidden), "crop": self.crop,
                              "tier": creds.tier}, now=self.clock())
        except ValueError:
            return
        self.kick()

    def on_transport_stats(self, msg: dict) -> None:
        """iframe ``stats``: kept for ``GET /state`` and forwarded to the peer as data-channel ``stats``.

        ``video_rx_overrun`` / ``audio_rx_overrun`` (receiver-side bitrate guard, the iframe already
        unsubscribed that track) end the visit with ``peer_protocol_violation``.
        """
        keep = ("tx_fps", "enc_fps", "tx_kbps", "rx_fps", "rx_kbps", "rtt_ms", "loss_pct", "dc_queue",
                "rx_w", "rx_h")
        self.stats = {k: msg.get(k) for k in keep if isinstance(msg.get(k), (int, float))
                      and not isinstance(msg.get(k), bool) and math.isfinite(msg.get(k)) and msg.get(k) >= 0}
        if self.cat_scene_active:
            # Local diagnostics may still be useful, but there is no remote
            # video stream whose receive stats need to cross the data channel.
            return
        if msg.get("softenc_overloaded") is True:
            transport().prefer_vp8()
        if self.peer is None or not self.ready_exchanged or self.finalizing:
            return
        overrun = [kind for kind in ("video", "audio") if msg.get(f"{kind}_rx_overrun") is True]
        if overrun:
            # Receiver-side bitrate guard (§4.7): the iframe saw the peer's inbound video / voice above
            # VISIT_RX_GUARD_RATIO x the tier cap for VISIT_RX_GUARD_WINDOW_S and already unsubscribed it.
            # Local self-protection only: measured and reported by this machine, so never grounds for a ban.
            for kind in overrun:
                self._count_anomaly(f"{kind}_rx_overrun", streak=False)
            logger.warning("visit %s: peer %s bitrate over the tier cap, ending", self.visit_id[:6], "/".join(overrun))
            self.request_finalize("peer_protocol_violation")
            return
        wire = {"rx_fps": float, "rx_kbps": int, "rtt_ms": int, "loss_pct": float, "rx_w": int, "rx_h": int}
        if not all(k in self.stats for k in wire):
            return
        payload = {"t": "stats", "v": 1, **{k: cast(self.stats[k]) for k, cast in wire.items()}}
        if msg.get("qlr") in ("none", "bandwidth", "cpu", "other"):
            payload["qlr"] = msg["qlr"]
        try:
            self.outbox.send(payload, now=self.clock())
        except ValueError:
            return
        self.kick()

    def bind_replay_frames(self) -> list[dict]:
        """Frames a freshly bound display socket must get again (PR-09b ``visit_bind``, §4.5).

        A host still waiting for its guest gets ``invite_ready`` (with the
        invite code, only on bound sockets); a host whose family has not
        answered yet gets the same ``visit_invite`` (original deadline).
        """
        creds = self.creds
        frames: list[dict] = []
        if self.side == "host" and self.phase == PHASE_INVITE_READY and creds is not None:
            frame = {"type": "visit_state_change", "action": PHASE_INVITE_READY, "side": self.side,
                     "visit_mode": self.visit_mode,
                     "visit_id": self.visit_id, "invite_expires_at": creds.invite_expires_at,
                     "transport": creds.transport, "ts": self.wall()}
            if self.direct:
                frame["target_user_id"] = self.target_user_id
            else:
                frame["invite_code"] = creds.invite_code
            frames.append(frame)
        if self.side == "host" and self.phase == PHASE_AWAITING and self._invite_frame is not None:
            frames.append(dict(self._invite_frame))
        if self.cat_scene_active:
            for actor in ("self", "peer"):
                pose = self._cat_pose_commits.get(actor)
                if pose is not None:
                    frames.append(self._cat_pose_frame(
                        actor, "commit", pose,
                        seq=pose.get("seq") if isinstance(pose.get("seq"), int) else None,
                    ))
            if self._cat_world_commit is not None:
                frames.append(self._cat_world_frame(
                    "commit", self._cat_world_commit,
                    seq=self._cat_world_commit.get("seq")
                    if isinstance(self._cat_world_commit.get("seq"), int) else None,
                ))
        return frames

    def replay_for_bind(self) -> None:
        """Queue :meth:`bind_replay_frames` on the ordered display queue (``visit_bind``).

        Taken and queued synchronously when the socket binds: frames queued
        earlier go out first, frames of later transitions after, so an older
        snapshot never lands behind a newer phase.
        """
        for frame in self.bind_replay_frames():
            self._post_display(frame)

    # -- Media --

    def media_snapshot(self) -> dict:
        """The full ``media`` state of this phase (§4.3; never ``true`` before ``ready``).

        Voice is symmetric (OD-15 v4): both sides publish their own TTS output
        and play the peer's, only after ``ready``, only while
        ``visitVoiceEnabled`` is on and only when the current credentials carry
        Servers' ``publish.audio`` as a literal true (latched, see
        :meth:`_voice_gate`; older Servers: no audio at all). With voice off this side neither sends nor plays neko audio. A
        TTS fallback keeps the track published but silent. Voice is off from
        the moment the visit starts ending: the tap carries the shared TTS
        chain, so once private chat is back nothing more may reach the room.
        """
        if self.cat_scene_requested:
            # The vendor room remains the reliable data channel, but the
            # official cat client creates no video or TTS audio tracks.
            snap: dict[str, Any] = {
                "crop": self.crop,
                "ladder": self.ladder,
                "publish": False,
                "subscribe": False,
                "audio_publish": False,
                "audio_subscribe": False,
            }
            if self.peer is not None:
                # Host learns the peer vid from the verified hello; the
                # transport still needs it for targeted data-channel sends.
                snap["peer_vid"] = self.peer.vid
                snap["peer_crop"] = self.peer.crop
            return snap
        voice = bool(self.ready_exchanged and not self.finalizing and self.voice.enabled and self._voice_gate())
        snap: dict[str, Any] = {"crop": self.crop, "ladder": self.ladder, "audio_publish": voice, "audio_subscribe": voice}
        if self.side == "guest":
            snap["publish"] = bool(self.ready_exchanged and self.video_ok)
        else:
            peer_video = bool(self.peer is not None and self.peer.video)
            snap["subscribe"] = bool(self.ready_exchanged and peer_video and self.video_ok)
            if self.peer is not None:
                snap["peer_vid"] = self.peer.vid
                snap["peer_crop"] = self.room.peer_crop if self.room is not None else self.peer.crop
        return snap

    async def send_media(self) -> bool:
        return await self.transport.send({"type": "media", **self.media_snapshot()})

    # -- Timing --

    async def _pump_loop(self) -> None:
        """Flush the outbox, acks and heartbeats; wakes on :meth:`kick` or every 250 ms."""
        # Stopped pumps never resume: if cancellation is swallowed by uncooperative writes returning normally, do not flush deregistered runtimes.
        # Check _pump_stop, set only when cancelling pumps, not _terminated set at shutdown entry; subsequent
        # closing lines and peer acknowledgments still require pumping.
        while not self._pump_stop:
            try:
                # Keep the wait in this task: an arriving kick must not
                # swallow external cancellation of a retired session.
                async with asyncio.timeout(_PUMP_IDLE_S):
                    await self._kick_event.wait()
            except asyncio.TimeoutError:
                pass  # Without kicks, flush at ordinary idle intervals.
            self._kick_event.clear()
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - One send failure cannot stop all visit outbound work.
                logger.warning("visit %s: pump failed: %r", self.visit_id[:6], exc)

    async def flush(self, *, force_ack: bool = False) -> None:
        """Send what the outbox releases now (plus the owed ``ack`` and a due heartbeat).

        ``force_ack`` sends an owed ``ack`` without waiting for the coalescing
        window (right before the iframe is stopped).
        """
        now = self.clock()
        ack = self.sequencer.poll_ack(now, force=force_ack)
        if ack is not None and ack > 0:
            if self.outbox.leave_done(now):
                # Local leave completed, so queues emit no frames and enqueuing loses delivery while clearing debt. Send peer-leave ack directly.
                await self.transport.send(self.outbox.final_ack_frame(ack, now=now).to_ws())
            else:
                self.outbox.send({"t": "ack", "v": 1, "seq": ack}, now=now)
        if self.joined and self.peer is not None and not self.finalizing and self.liveness.heartbeat_due(now):
            lp_seen = self.room.max_lp_seen if self.room is not None else 0
            self.outbox.send({"t": "hb", "v": 1, "lp_seen": lp_seen, "crop": self.crop,
                              "hidden": bool(self.local_hidden)}, now=now)
        frames = self.outbox.due(now)
        for frame in frames:
            if await self.transport.send(frame.to_ws()):
                try:
                    self.on_frame_sent(frame)
                except Exception as exc:  # noqa: BLE001 - Accounting errors must neither drop nor leave unrolled-back later frames in this batch.
                    logger.warning("visit %s: on_frame_sent failed: %r", self.visit_id[:6], exc)
            else:
                # Failed writes immediately retry required frames; failed initial sends do not start leave grace/wrap_up timers.
                self.outbox.write_failed(frame, now=self.clock())
        if self.outbox.delivery_failed and not self.finalizing:
            self.request_finalize("delivery_failed")

    def on_frame_sent(self, frame: Any) -> None:
        """Bookkeeping after an outbox frame went out (the pump, or the page re-entry flush)."""
        now = self.clock()
        if frame.seq:
            # First actual writes start leave grace/delivery timers, whether initial delivery or retransmission.
            self.outbox.written(frame, now=now)
        if frame.seq or frame.t == "hb":
            self.liveness.on_message_sent(now)
        if frame.t == "wrap_up" and self.room is not None:
            # Report retransmits too: initial sends may target displaced connections; this retry may be first actual delivery.
            # Step timers start on first successful write only; later retries never postpone them, enforced by room.
            self.room.on_wrap_up_sent(frame.payload.get("ph"), now)

    async def tick(self) -> None:
        """Timers of this visit; called by :func:`visit_sweep_loop` every ``VISIT_SWEEP_INTERVAL_S``."""
        if self.finalizing:
            return
        now = self.clock()
        if not self.host.is_current():
            self.request_finalize("manager_replaced")
            return
        # Check liveness before connection deadlines: reload capability timers cap at absolute remaining grace, so simultaneous
        # expiry means local_page_lost, not unsupported visit capabilities.
        verdict = self.liveness.tick(now)
        if verdict is not None:
            self.request_finalize(self.leave_verdict_reason(verdict), peer_reason=self.pending_peer_reason)
            return
        if self._preflight_deadline is not None and now >= self._preflight_deadline:
            self.request_finalize("unsupported", status_details={"reason": "preflight_timeout"})
            return
        if self._sdk_deadline is not None and now >= self._sdk_deadline:
            self.request_finalize("unsupported", status_details={"reason": "sdk_timeout"})
            return
        if self._join_deadline is not None and now >= self._join_deadline and not self.joined:
            # Already joined but writing bounded _JOURNAL_OPEN_MAX_S headers: never end for room-entry timeout.
            self.request_finalize("relay_lost")
            return
        if self._accept_deadline is not None and now >= self._accept_deadline and not self.ready_exchanged:
            self.request_finalize("declined")
            return
        if (self.grant is not None and self.joined and self._renew_task is None
                and (self._renew_retry_at is None or now >= self._renew_retry_at) and self.grant.refresh_due()):
            self._renew_task = self.spawn(self._renew_grant())
        if self.room is not None:
            self.apply_effects(self.room.on_tick(now))
            if self.finalizing:
                return
            self._check_duration(now)
        elif self.cat_scene_active and self.activated:
            self._check_cat_duration(now)
        if self.spool is not None and self.spool.fsync_due(now):
            self.spawn(self.spool.fsync(now))

    def _check_duration(self, now: float) -> None:
        if self.started_at_mono is None or self.room is None:
            return
        elapsed = now - self.started_at_mono
        if elapsed >= VISIT_MAX_DURATION_S:
            self.request_finalize("max_duration")
            return
        if not self._ending_soon_sent and elapsed >= VISIT_MAX_DURATION_S - VISIT_ENDING_SOON_S:
            self._ending_soon_sent = True
            ends_at = (self.started_at_wall or self.wall()) + VISIT_MAX_DURATION_S
            self.spawn(self.push("ending_soon", ends_at=ends_at))
        if not self._time_up_sent and elapsed >= VISIT_MAX_DURATION_S - VISIT_TIME_UP_WRAP_UP_S:
            self._time_up_sent = True
            self.apply_effects(self.room.on_time_up(now))
            return
        if (self.room.phase == "active" and self.last_text_at is not None and not self.room.peer_hidden
                and now - self.last_text_at >= VISIT_IDLE_TIMEOUT_S):
            self.request_finalize("idle_timeout")

    def _check_cat_duration(self, now: float) -> None:
        """Keep the shared hard cap without dialogue wrap-up or text idle rules."""
        if self.started_at_mono is None:
            return
        elapsed = now - self.started_at_mono
        if elapsed >= VISIT_MAX_DURATION_S:
            self.request_finalize("max_duration")
            return
        if not self._ending_soon_sent and elapsed >= VISIT_MAX_DURATION_S - VISIT_ENDING_SOON_S:
            self._ending_soon_sent = True
            ends_at = (self.started_at_wall or self.wall()) + VISIT_MAX_DURATION_S
            self.spawn(self.push("ending_soon", ends_at=ends_at))

    async def _renew_grant(self) -> None:
        try:
            refreshed = await self.grant.ensure_fresh()  # type: ignore[union-attr]
            if refreshed and not self.finalizing:
                # Visit finalized while awaiting Servers: do not send afterward, behind leave/stop to the page.
                await self.transport.send(self._credentials_message(refresh=True))
            self._renew_failures = 0
            self._renew_retry_at = None
        except cr.VisitRoomEnded:
            self.request_finalize("kicked")
        except Exception as exc:  # noqa: BLE001 - All server/network/page-write failures back off.
            logger.warning("visit %s: vendor grant renewal failed (%s)", self.visit_id[:6],
                           getattr(exc, "code", None) or type(exc).__name__)
            # Back off transient errors rather than retry every tick, amplifying outages with dozens of requests per visit/minute.
            self._renew_failures += 1
            delay = min(_RENEW_RETRY_MAX_S, _RENEW_RETRY_BASE_S * 2 ** (self._renew_failures - 1))
            self._renew_retry_at = self.clock() + delay
        finally:
            self._renew_task = None

    # -- Reception --

    async def accept(self, accept: bool) -> tuple[int, dict]:
        """``POST /rooms/{visit_id}/accept`` (host): activate first, ``ready`` last."""
        if self.side != "host" or self.phase != PHASE_AWAITING or self.peer is None:
            return 404, {"error": "no_pending_invite"}
        if self.accepted is not None:
            return 409, {"error": "already_decided"}
        self.accepted = bool(accept)
        if not accept:
            self.request_finalize("declined")
            return 200, {"ok": True}
        self._accept_deadline = None
        # Accepted with acceptance deadlines removed: activation+ready must finish despite HTTP cancellation/page disconnection,
        # or visits neither start nor retain rejection deadlines, locking routes forever. Runtime owns tasks and cancels at cleanup.
        accepting = self.spawn(self._accept_flow(), name="accept")
        await asyncio.shield(accepting)
        return 200, {"ok": True}

    async def _accept_flow(self) -> None:
        try:
            await asyncio.wait_for(self.activate(), timeouts().activation())
        except asyncio.TimeoutError:
            logger.warning("visit %s: activation exceeded its allowance", self.visit_id[:6])
            self.request_finalize("declined")
            return
        except Exception as exc:  # noqa: BLE001 - Failed isolated sessions mean no visit speech.
            logger.warning("visit %s: activation failed: %r", self.visit_id[:6], exc)
            self.request_finalize("llm_error")
            return
        if self.finalizing:
            return
        # When ready sends, local handling of peer lines must already work.
        self.outbox.send({"t": "ready", "v": 1}, now=self.clock())
        self.ready_exchanged = True
        self.kick()
        await self.send_media()
        await self._after_start()

    async def on_ready(self) -> None:
        """Guest: the host's ``ready`` arrived; activate before the first turn."""
        if self.side != "guest" or self.ready_exchanged or self._activation is not None or self.finalizing:
            return
        self.liveness.on_ready(self.clock())
        # ready is reliable: on_recv owns its protected batch delivery; cancelled receive processing still completes
        # ready, and subsequent receives wait, preventing later lines being dropped as early arrivals.
        await self._ready_flow()

    async def _ready_flow(self) -> None:
        # Activate synchronously in receives so later lines have rooms, with bounded waits to avoid blocking heartbeats/leave.
        try:
            await asyncio.wait_for(self.activate(), timeouts().activation())
        except asyncio.TimeoutError:
            logger.warning("visit %s: activation exceeded its allowance", self.visit_id[:6])
            self.request_finalize("llm_error")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("visit %s: activation failed: %r", self.visit_id[:6], exc)
            self.request_finalize("llm_error")
            return
        if self.finalizing:
            return
        self.ready_exchanged = True
        await self.send_media()
        await self._after_start()

    async def _after_start(self) -> None:
        # Earlier send_media/page writes may stall; if finalization began meanwhile, never mark the page active again.
        if self.finalizing:
            return
        await self.push(
            "started",
            peer_name=self.peer.ui_display if self.peer is not None else None,
            peer_short_id=self.peer.short_id if self.peer is not None else None,
            peer_crop=self.room.peer_crop if self.side == "host" and self.room else None,
            cat_scene=VISIT_CAT_SCENE_VERSION if self.cat_scene_active else None,
            self_cat_asset=self.cat_asset if self.cat_scene_active else None,
            peer_cat_asset=(self.peer.cat_asset if self.cat_scene_active and self.peer is not None else None),
        )
        if self.finalizing:
            return
        if self.side == "guest":
            await self.push("departed")
            if self.finalizing:
                return
        if not self.cat_scene_active:
            self.start_opening_line()

    # -- Activation --

    async def activate(self) -> None:
        """The single activation: isolated session, proactive parked, spool, ``VisitRoom`` active."""
        if self.activated or self._activation is not None:
            return
        # Independent task: finalization awaits termination through _settle_activation before closing spool/sessions.
        task = asyncio.ensure_future(self._activate())
        self._activation = task
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            task.cancel()  # Caller timeout/cancellation cancels activation too.
            raise
        if not task.cancelled():
            task.result()  # Propagate activation failures to callers; shutdown cancellation returns silently, with callers observing finalizing.

    async def _settle_activation(self) -> None:
        """Let an in-flight activation notice ``finalizing`` and stop before teardown (bounded)."""
        task = self._activation
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeouts().activation())
        except asyncio.TimeoutError:
            task.cancel()
        except Exception:  # noqa: BLE001 - Initiators handle activation failures; await completion only here.
            return

    async def _activate(self) -> None:
        peer = self.peer
        creds = self.creds
        if peer is None or creds is None:
            raise RuntimeError("activation before the peer verified")
        if self.cat_scene_requested:
            if not self.cat_scene_active:
                raise RuntimeError("cat-scene activation before capability agreement")
            self.memory_enabled = False
            self.voice = VoiceState(enabled=False)
            self.host.park_proactive()
            self.activated = True
            now = self.clock()
            self.started_at_mono = now
            self.started_at_wall = self.wall()
            self.last_text_at = None
            self._set_phase(PHASE_ACTIVE)
            return
        from config.prompts.prompts_visit import build_visit_instructions, get_family_neutral_term
        memory = process().memory()

        settings = await self.deps.settings()
        if self.finalizing:
            return
        self.memory_enabled = bool(settings.get("visitMemoryEnabled", VISIT_MEMORY_DEFAULT))
        self.voice = VoiceState(enabled=bool(settings.get("visitVoiceEnabled", VISIT_VOICE_DEFAULT)))
        self.lang = process().prompt_lang()
        ctx = await self.deps.character_context()
        if self.finalizing:
            return
        self.family_names = tuple(getattr(ctx, "family_names", ()) or ())
        self.char_names = tuple(getattr(ctx, "char_names", ()) or ())
        protected = protected_live_display_names(self.lang, self.family_names)
        ui_display = sanitize_display_name(peer.raw_display, protected_names=protected) or ""
        peer.ui_display = ui_display
        peer.display = ui_display or f"{self.speaker_label('peer_cat')} {process().short_code(peer.uid)}".strip()
        memory_protected = protected_display_names(self.lang, self.family_names, self.char_names)
        subjects = memory.recall_subjects({
            "own_uid": creds.visit_uid, "peer_uid": peer.uid, "peer_char_tag": peer.char_tag,
        })
        memory_block = ""
        try:
            memory_block = await self.deps.memory_block(
                self.lanlan_name, own_uid=creds.visit_uid, own_char=self.lanlan_name, peer_uid=peer.uid,
                peer_display=peer.raw_display, subjects=subjects, lang=self.lang,
                own_char_uid=self.character_uid, config_dir=self.config_dir,
                handoff=self._summary_handoff, protected_names=memory_protected,
                generic_label=self.speaker_label("peer_cat"),
            )
        except Exception as exc:  # noqa: BLE001 - Missing memory blocks mean empty opening context.
            logger.warning("visit %s: memory block unavailable: %s", self.visit_id[:6], type(exc).__name__)
        instructions = build_visit_instructions(
            self.lanlan_name, self.side, self.lang, persona_text=self.persona_text,
            memory_block=memory_block, peer_display=peer.display,
        )
        self.neutral_term = get_family_neutral_term(self.lang)
        if self.finalizing:
            return
        # Once session/spool attaches to self, finalization owns closure after activation settles.
        self.session = await self.deps.create_session(self.lanlan_name, self.side,
                                                      instructions=instructions, lang=self.lang)
        if self.finalizing:
            if self._terminated:
                # Activation outlasted finalization waits and teardown closed before clients attached; late clients close themselves.
                self._close_session_in_background()
            return
        self.host.park_proactive()
        await self._open_spool(subjects)
        if self.finalizing:
            chain_pending = self._files_deferred and not self._deferred_files_done
            if self._files_done and not chain_pending and self._seal_settled() and not self._shutdown_started \
                    and not self._spool_finalized and self.spool is not None:
                # Spool absent during sealing: late spool closes itself and marks finalized.
                reason = self.finalize_reason or "route_end"
                process().spawn_background(self.character_uid, lambda: self._finalize_late_spool(reason))
            return
        self.room = VisitRoom(self.side, peer_crop=peer.crop, rng=self.deps.rng,
                              reply_gap_s=self.deps.reply_gap_s,
                              human_reply_grace_s=self.deps.human_reply_grace_s)
        self.activated = True
        now = self.clock()
        self.started_at_mono = now
        self.started_at_wall = self.wall()
        self.last_text_at = now
        self._set_phase(PHASE_ACTIVE)
        if self.voice.tts_on:
            # The first line's start timeout counts from its first push, TTS cold start included: start the worker now.
            self.spawn(self.host.warm_speech(), name="tts-warm")

    async def _summary_handoff(self) -> None:
        memory = process().memory()

        creds = self.creds
        if creds is None or self.peer is None:
            return
        await memory.handoff(
            self.config_dir, own_uid=creds.visit_uid, own_char_uid=self.character_uid,
            peer_uid=self.peer.uid, start_summary=self._start_previous_summary,
            is_live=process().is_live, opening_visit_id=self.visit_id,
        )

    def _start_previous_summary(self, spool: Any) -> Awaitable[Any]:
        family = self.family_names
        return process().spawn_background(
            self.character_uid, lambda: self.deps.commit_summary(spool, family_names=family),
        )

    async def _open_spool(self, subjects: list) -> None:
        memory = process().memory()

        creds = self.creds
        peer = self.peer
        if creds is None or peer is None:
            return
        try:
            pair_id = memory.pair_id(creds.visit_uid, peer.uid)
            peer_char_id = memory.peer_char_id(peer.uid, peer.char_tag)
        except Exception as exc:  # noqa: BLE001 - Cannot derive peer subject: omit visit memory.
            logger.warning("visit %s: peer subjects not derivable: %s", self.visit_id[:6], type(exc).__name__)
            self.memory_enabled = False
            return
        spool = memory.spool(self.config_dir, self.visit_id)
        memory_on = bool(self.memory_enabled and subjects)
        # Threaded state writes survive waiter cancellation; use separate tasks for finalization to settle after activation cancellation.
        writing = asyncio.ensure_future(spool.write_state(memory.new_state(
            own_uid=creds.visit_uid, own_char=self.lanlan_name, own_char_uid=self.character_uid,
            pair_id=pair_id, peer_uid=peer.uid, peer_char_id=peer_char_id, memory_enabled=memory_on,
        )))
        writing.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            await asyncio.shield(writing)
            if memory_on:
                await spool.open({
                    "v": 1, "visit_id": self.visit_id, "role": self.side, "own_uid": creds.visit_uid,
                    "own_char": self.lanlan_name, "own_char_uid": self.character_uid, "pair_id": pair_id,
                    "peer_uid": peer.uid, "peer_char_id": peer_char_id, "peer_char_tag": peer.char_tag,
                    "started_at": self.wall(), "lang": self.lang or "und",
                }, now=self.clock())
        except asyncio.CancelledError:
            # Cancellation during state writing/spool opening from timeout/finalization may still leave persisted state because workers
            # finish. Attach spool for finalization marking, preventing startup backfill misclassifying it as a crash.
            # Also reset formerly enabled memory to off: no transcript will exist, or startup retries nonexistent transcripts forever without settlement.
            # If state was never written, finalization writes fail and log only.
            self.memory_enabled = False
            self.spool = spool
            if not writing.done():
                # Finalization update_state cannot run first against absent files; later initial writes would leave unfinalized state.
                self._state_writing = writing
            if memory_on:
                self._memory_off_unsaved = True
            raise
        except Exception as exc:  # noqa: BLE001 - Spool unavailable: keep visiting without visit memory.
            logger.warning("visit %s: spool not opened: %s", self.visit_id[:6], type(exc).__name__)
            if memory_on:
                # State already said memory enabled: reset off or startup submits nonexistent transcripts forever.
                # If the same disk fault prevents resetting, remember it and include with finalized writes.
                try:
                    await spool.update_state(memory_enabled=False)
                except Exception as state_exc:  # noqa: BLE001
                    logger.warning("visit %s: memory-off state not written: %s", self.visit_id[:6],
                                   type(state_exc).__name__)
                    self._memory_off_unsaved = True
            memory_on = False
        self.memory_enabled = memory_on
        self.spool = spool
        if not memory_on:
            return
        try:
            await memory.roster(self.config_dir, own_uid=creds.visit_uid).upsert(
                peer.uid, self.lanlan_name, pair_id=pair_id, peer_char_id=peer_char_id,
                char_tag=peer.char_tag, display_name=peer.ui_display, now=self.wall(),
                visit_id=self.visit_id,
            )
        except Exception as exc:  # noqa: BLE001 - Rosters are auxiliary; failures cannot affect opened transcripts.
            logger.warning("visit %s: peer roster not updated: %s", self.visit_id[:6], type(exc).__name__)

    # -- Input takeover, registry entry --

    async def _voice_dispatcher(self, _lanlan: str, _transcript: str, **_kwargs: Any) -> bool:
        await self._voice_unavailable()
        return True

    async def _voice_unavailable(self) -> None:
        now = self.clock()
        if now - self._last_voice_status >= _VOICE_STATUS_THROTTLE_S:
            self._last_voice_status = now
            await self.status("VISIT_VOICE_UNAVAILABLE")

    async def on_start_session(self, message: dict) -> bool:
        """Text: acknowledged only (no ordinary text session). Audio: refused while visiting."""
        request_id = message.get("request_id") if isinstance(message.get("request_id"), str) else None
        if message.get("input_type") == "audio":
            await self._voice_unavailable()
            await self.host.fail_session("audio", request_id)
            return True
        await self.host.ack_text_session(request_id)
        return True

    # ── State ──

    def _replay_lines(self) -> list[dict]:
        """Every line of this visit so far, ``(lp, side_rank)`` order: the journal plus what is still buffered.

        While the upload header is being written (or has not started: a
        verified ``hello`` before the local ``joined``) accepted lines live
        only in the backlog; a page reload then must still see them.
        """
        rows = list(self.journal.lines())
        for record in self._journal_backlog:
            if record.get("kind") == "line":
                rows.append({"lp": record["lp"], "side": record["side"], "from": record["speaker"],
                             "ts": record["ts"], "text": record["text"], "truncated": record["truncated"]})
        rows.sort(key=lambda r: (r["lp"], SIDE_RANK.get(r["side"], 2)))
        return rows

    def transcript_records(self) -> list[dict]:
        """The in-memory transcript (both sides, ``(lp, side_rank)`` order) for ``GET /transcript``."""
        return self._replay_lines()

    def snapshot(self) -> dict:
        """``GET /api/visit/state`` body for this character (never the invite code)."""
        creds = self.creds
        peer = self.peer
        transcript = [self.visit_line_payload_from_record(r) for r in self._replay_lines()[-50:]]
        reconnecting = self.phase != PHASE_ENDED and (
            self.liveness.self_disconnected_at is not None or self.liveness.page_departed_at is not None)
        # Cleanup has begun but takeover has not been released (before release or after a release error awaiting teardown retry): the page returns its input box on ending,
        # while visits still own input. Keep reporting the pre-cleanup phase, consistent with sending ending only after takeover release.
        phase = self.phase
        if phase == PHASE_ENDING and self.takeover_token is not None:
            phase = self._was_phase
        return {
            "active": self.phase not in (PHASE_ENDED,),
            "role": self.side, "side": self.side, "visit_id": self.visit_id, "phase": phase,
            "visit_mode": self.visit_mode,
            "transport": creds.transport if creds else None,
            "cat_scene": VISIT_CAT_SCENE_VERSION if self.cat_scene_active else None,
            # Cat scenes have no room or transcript; this tells a reloaded page an ending visit had started.
            "cat_started": bool(self.cat_scene_active and self.activated),
            "self_cat_asset": self.cat_asset if self.cat_scene_active else None,
            "peer_cat_asset": peer.cat_asset if self.cat_scene_active and peer is not None else None,
            "cat_poses": None if not self.cat_scene_active else {
                actor: dict(self._cat_pose_commits[actor]) if actor in self._cat_pose_commits else None
                for actor in ("self", "peer")
            },
            "cat_world": (None if not self.cat_scene_active or self._cat_world_commit is None
                          else dict(self._cat_world_commit)),
            "tier": creds.tier if creds else None,
            "crop": self.crop,
            "peer": None if peer is None else {
                "cat_name": peer.ui_display, "short_id": peer.short_id, "human_label": None,
                "lang": peer.lang, "hidden": bool(self.room.peer_hidden) if self.room else False,
            },
            # Page reloads (before the transport page rejoins the room) also count as reconnecting: no page can send or receive frames then.
            "connected": self.joined and not reconnecting,
            "reconnecting": reconnecting,
            "rtt_ms": self.stats.get("rtt_ms"), "rx_fps": self.stats.get("rx_fps"),
            "tx_fps": self.stats.get("tx_fps"),
            "reconnects": self.reconnects,
            "anomalies": self.anomaly_count(),
            "invite_expires_at": creds.invite_expires_at if creds and self.side == "host" else None,
            "credentials_expires_at": creds.expires_at if creds else None,
            "cross_region": bool(creds.cross_region) if creds else False,
            "memory_pending": bool(self.memory_enabled),
            "debrief": {"pending": False},
            "room": self.room.snapshot() if self.room is not None else None,
            "transcript": transcript,
        }

    def anomaly_count(self) -> int:
        return (self.room.anomalies_total if self.room is not None else 0) + self.pre_room_anomalies
