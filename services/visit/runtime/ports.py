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

"""Contracts between one visit and the process that owns its lifetime.

A session only manages its own work. The host owns external registration,
pending writes surviving the session, process shutdown and credential I/O.
The callbacks for mutable limits and shutdown generation are live reads.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol

from services.visit.credentials import VisitCredentials, VisitGrant
from services.visit.host import HostBinding
from services.visit.line_speaker import SpeechRouter, SpeechStream, VoiceState
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")


class VisitHost(Protocol):
    """Session-manager capabilities used by one visit runtime."""

    lanlan_name: str

    def is_current(self) -> bool:
        """False once the character's manager was replaced (``manager_replaced``)."""

    def precondition_failure(self, *, allow_goodbye_silent: bool = False) -> Optional[str]:
        """Why a visit cannot start now (``voice_session_active`` / ``goodbye_silent`` / ``busy``), or None."""

    async def interrupt_main_turn(self, timeout: float) -> bool:
        """Stop a reply the ordinary session is producing; False when it did not settle in time.

        Holds the ordinary session's owed turn wrap-up (renewal check, final
        swap, queued agent callbacks) unconditionally on entry -- whether or
        not a reply is running, even without a session -- until
        :meth:`release_turn_wrap_up`: a debt owed from an earlier turn must
        not be paid while the visit is being admitted either.
        """

    def release_turn_wrap_up(self) -> None:
        """The visit handed the session back: settle the wrap-up held by ``interrupt_main_turn`` (once).

        Not called at shutdown: once released, the session going idle would
        settle it mid-shutdown (a renewal, a swap) right before the exit.
        """

    def display_bound(self) -> bool:
        """Whether the character's current display socket passed ``visit_bind`` (§4.5)."""

    async def send_frame(self, payload: dict) -> bool:
        """One display-socket frame (``visit_*``); False when it could not be written or the socket is unbound."""

    async def send_status(self, code: str, details: Optional[dict] = None) -> bool:
        """``{type:'status', message:{code, details}}`` (§4.5); never carries text or tickets."""

    def acquire_takeover(self, dispatcher: Callable[..., Awaitable[bool]], sink: Callable[[dict], bool]) -> Any:
        """Take over the session for ``neko_visit``; raises when another owner holds it."""

    def release_takeover(self, token: Any) -> bool:
        """Release exactly ``token``."""

    async def interrupt_ordinary_speech(self) -> None:
        """Cut ordinary speech right after acquiring the takeover."""

    def hold_callbacks(self, sink: Callable[[dict], bool]) -> Any:
        """Park respond-type callbacks in ``sink`` (independent of the takeover)."""

    def release_callback_hold(self, token: Any) -> bool:
        """Stop parking callbacks."""

    def resubmit_callbacks(self, callbacks: Iterable[dict]) -> None:
        """Hand parked callbacks back to ordinary proactive delivery (declined when impossible)."""

    def open_speech_stream(
        self, *, metadata: dict, request_id: str, on_enqueued: Callable[[int], None],
        on_failed: Optional[Callable[[], None]] = None,
    ) -> Optional[SpeechStream]:
        """One streaming mirror speech (``SessionManager.open_mirror_speech_stream``, PR-09b).

        ``on_failed()`` is called once if the stream stops without its end
        marker (TTS start / enqueue error, no worker, turn taken over).
        """

    async def warm_speech(self) -> None:
        """Start the TTS worker before the first line opens a stream (it can take seconds); never raises."""

    async def mirror_user_input(self, text: str, *, metadata: dict, request_id: Optional[str]) -> None:
        """Record the family's visit line in the sync stream (never in private chat history)."""

    async def mirror_assistant_output(
        self, text: str, *, metadata: dict, request_id: str, finalize_turn: bool = False,
    ) -> None:
        """Show an assistant line without speaking it, optionally closing its normal reply lifecycle."""

    async def render_chat_blocks(self, blocks: list[dict], *, request_id: str, source_name: str) -> bool:
        """Render a system message with blocks (debrief chips)."""

    def park_proactive(self) -> None:
        """``_park_proactive_for_goodbye`` at activation."""

    def last_user_input(self) -> float:
        """Wall time of the latest ordinary user input (0 when none)."""

    async def wait_turn_idle(self, timeout: float, *, start_window: float = 0.0) -> None:
        """Wait until the ordinary session is not producing a reply (bounded).

        ``start_window`` > 0: first wait up to that long for a reply to start
        (input that was just ingressed may not have started one yet).
        """

    async def ack_text_session(self, request_id: Optional[str]) -> None:
        """Acknowledge a text ``start_session`` without starting an ordinary text session."""

    async def fail_session(self, mode: str, request_id: Optional[str]) -> None:
        """Answer a ``start_session`` the visit refuses (voice while visiting)."""


class RuntimeDeps(Protocol):
    """Per-session dependencies provided by the application or a local harness."""

    config_dir: Callable[[], Path]
    fetch_credentials: Callable[..., Awaitable[VisitCredentials]]
    fetch_pubkeys: Callable[[], Awaitable[Any]]
    load_blocklist: Callable[[Path], Awaitable[Any]]
    record_account: Callable[[str, str], Awaitable[Any]]
    cancel_room: Callable[..., Awaitable[Any]]
    settings: Callable[[], Awaitable[dict]]
    create_session: Callable[..., Awaitable[Any]]
    character_context: Callable[[], Awaitable[Any]]
    memory_block: Callable[..., Awaitable[str]]
    commit_region: Callable[..., Awaitable[Any]]
    commit_summary: Callable[..., Awaitable[Any]]
    schedule_upload: Callable[[str], Any]
    rng: random.Random
    reply_gap_s: tuple[float, float]
    human_reply_grace_s: float


@dataclass(frozen=True, slots=True)
class SessionMemory:
    """Read lazily after activation so a cat-only visit needs no memory adapter."""

    recall_subjects: Callable[[dict], list]
    pair_id: Callable[[str, str], str]
    peer_char_id: Callable[[str, str], str]
    roster: Callable[..., Any]
    spool: Callable[[Path, str], Any]
    new_state: Callable[..., dict]
    handoff: Callable[..., Awaitable[Any]]
    track_summary: Callable[..., Awaitable[Any]]
    resolve_char_name: Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class SessionTransport:
    """Only the host knows the WebSocket adapter and concrete transport drivers."""

    new_session: Callable[[Any], Any]
    register: Callable[[Any], Any]
    unregister: Callable[[Any], Any]
    is_attached: Callable[[str, str], bool]
    credentials_message: Callable[..., dict]
    new_grant: Callable[..., VisitGrant]
    new_liveness: Callable[[str, float], Any]
    new_outbox: Callable[..., Any]
    new_sequencer: Callable[..., Any]
    new_limiter: Callable[..., Any]
    new_bucket: Callable[..., Any]
    pause_peer_absent: str
    pause_peer_away: str
    pause_self_reconnect: str
    take_codec: Callable[[], str]
    prefer_vp8: Callable[[], None]


@dataclass(frozen=True, slots=True)
class SessionProcess:
    """Application callbacks and ownership of work which can outlive a session."""

    defaults: Callable[[], RuntimeDeps]
    make_inbox: Callable[[], Any]
    cat_scene_enabled: Callable[[], bool]
    register: Callable[[Any], None]
    unregister: Callable[[Any], None]
    remember_recent: Callable[[Any], None]
    is_live: Callable[[str], bool]
    account_epoch: Callable[[], int | None]
    stop_generation: Callable[[], int]
    stopped_since: Callable[[int | None], bool]
    spawn_background: Callable[[str, Callable[[], Awaitable[Any]]], asyncio.Task]
    detach: Callable[[Awaitable[Any]], Any]
    keep_detached: Callable[[asyncio.Future], None]
    retry_record: Callable[..., Awaitable[None]]
    track_credentials: Callable[[asyncio.Future], None]
    track_room_cancel: Callable[[asyncio.Future], None]
    track_write: Callable[[asyncio.Future], None]
    track_cleanup: Callable[[asyncio.Future], None]
    memory: Callable[[], SessionMemory]
    new_room: Callable[..., Any]
    new_journal: Callable[..., Any]
    new_speech_router: Callable[[], SpeechRouter]
    new_voice_state: Callable[..., VoiceState]
    voice_default: Callable[[], bool]
    side_rank: Callable[[], dict[str, int]]
    run_debrief: Callable[..., Awaitable[None]]


@dataclass(frozen=True, slots=True)
class SessionNames:
    """Resolve display labels through the same host in hello, activation and speech."""

    short_code: Callable[[str], str]
    prompt_lang: Callable[[], str | None]
    speaker_label: Callable[[str, str | None], str]
    protected_live: Callable[..., Iterable[str]]
    protected_display: Callable[..., Iterable[str]]
    sanitize_display: Callable[..., str | None]


@dataclass(frozen=True, slots=True)
class SessionTimeouts:
    """Read budgets when each wait starts, including shutdown after a partial exit."""

    activation: Callable[[], float]
    interrupt: Callable[[], float]
    account_record: Callable[[], float]
    journal_open: Callable[[], float]
    ended_after_display: Callable[[], float]
    close_wait: Callable[[], float]
    reserved_send: Callable[[], float]
    shutdown_step: Callable[[], float]
    display_flush: Callable[[], float]
    seal: Callable[[], float]
    session_close: Callable[[], float]
    shutdown: Callable[[], float]
    shutdown_room_cancel: Callable[[], float]
    pump_idle: Callable[[], float]
    handoff_poll: Callable[[], float]
    voice_off_send: Callable[[], float]
    voice_off_page: Callable[[], float]
    renew_retry_base: Callable[[], float]
    renew_retry_max: Callable[[], float]
    voice_status_throttle: Callable[[], float]
    preflight: Callable[[], float]
    sdk: Callable[[], float]
    ending_soon: Callable[[], float]
    idle: Callable[[], float]
    max_duration: Callable[[], float]
    reconnect: Callable[[], float]
    time_up_wrap_up: Callable[[], float]
    inbox_handoff: Callable[[], float]


names = HostBinding(SessionNames)
process = HostBinding(SessionProcess)
transport = HostBinding(SessionTransport)
timeouts = HostBinding(SessionTimeouts)
