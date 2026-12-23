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

"""Process-level visit admission, host adapters, registry and shutdown.

The session state machine and its receive, speaking, cat scene and exit
pipelines live in services.visit.runtime. Generation counters, admission
locks and work that can outlive a visit have one owner here. Install the
host callbacks once, and read replaceable process state at call time.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from config.visit_settings import (  # noqa: F401
    VISIT_ACTIVATION_ALLOWANCE_S,
    VISIT_CAPS_PREFLIGHT_TIMEOUT_S,
    VISIT_CAPS_SDK_TIMEOUT_S,
    VISIT_CAT_SCENE_ENABLED,
    VISIT_CROP_DEFAULT,
    VISIT_ENABLED_DEFAULT,
    VISIT_ENDING_SOON_S,
    VISIT_HUMAN_REPLY_GRACE_S,
    VISIT_IDLE_TIMEOUT_S,
    VISIT_INBOX_HANDOFF_ABS_MAX_S,
    VISIT_LEAVE_GAP_GRACE_S,
    VISIT_MAX_DURATION_S,
    VISIT_MEMORY_DEFAULT,
    VISIT_PEER_MOTION_PER_S,
    VISIT_PEER_WORLD_PER_S,
    VISIT_REPLY_GAP_S,
    VISIT_SELF_RECONNECT_S,
    VISIT_SHUTDOWN_BUDGET_S,
    VISIT_SPOOL_DIRNAME,
    VISIT_SWEEP_INTERVAL_S,
    VISIT_TIME_UP_WRAP_UP_S,
    VISIT_TRANSCRIPT_MEMORY_TTL_S,
    VISIT_VIDEO_TIER_DEFAULT,
    VISIT_VOICE_DEFAULT,
)
from main_logic.visit import sanitize
from main_logic.visit.liveness import VisitLiveness
from main_logic.visit.limits import PeerRateLimiter, TokenBucket
from main_logic.visit.outbox import (
    PAUSE_PEER_ABSENT,
    PAUSE_PEER_AWAY,
    PAUSE_SELF_RECONNECT,
    InboxSequencer,
    VisitOutbox,
)
from main_routers.visit_router import credentials as cr
from main_routers.visit_router import inbox_handoff
from main_routers.visit_router.host_port import ManagerHost, VisitHost
from main_routers.visit_router.line_speaker import SpeechRouter, VoiceState
from main_routers.visit_router.runtime_common import (  # noqa: F401
    ABORT_REASONS,
    EXPLICIT_VENDOR_LEAVES,
    FINALIZE_REASONS,
    KICKED_VENDOR_REASONS,
    PHASE_ACTIVE,
    PHASE_AWAITING,
    PHASE_ENDED,
    PHASE_ENDING,
    PHASE_INVITE_READY,
    PHASE_JOINING,
    PHASE_PENDING,
    STATUS_FOR_REASON,
    WAITING_PHASES,
    leave_reason_for,
    side_prefix,
)
from main_routers.visit_router.runtime_rx import ReceiveMixin, PeerInfo  # noqa: F401
from main_routers.visit_router.runtime_talk import TalkMixin  # noqa: F401
from main_routers.visit_router.transport_ws import (
    VisitTransportSession,
    build_credentials_message,
    register_transport_session,
    unregister_transport_session,
)
from main_routers.visit_router.transcript_upload import UploadJournal
from main_routers.visit_router import local_context, transport_ws
from services.visit.runtime import ports as _ports
from services.visit.runtime.ports import logger
from services.visit.runtime.scene import _CAT_ACTION_KINDS, _U32_MAX  # noqa: F401
from services.visit.runtime.session import VisitRuntime, _CAT_ASSET_IDS  # noqa: F401
from utils.takeover_lease import (  # noqa: F401
    LeasePhase,
    TakeoverConflictError,
    TakeoverKind,
    TakeoverLease,
    bind_session_manager_takeover_lease,
    bind_takeover_token_to_lease,
    get_takeover_lease_registry,
)
from utils.visit_route_state import (
    VISIT_ROUTE_KIND,
    activate_visit_route,
    finalize_visit_route_state,
    get_visit_route_state,
)
from utils.visit_wire import (  # noqa: F401
    CAT_WORLD_INTENT_FIELDS,
    CAT_WORLD_INTENT_KINDS,
    CAT_WORLD_STATE_FIELDS,
    CAT_POSE_FACINGS,
    CAT_POSE_FIELDS,
    CAT_POSE_MODES,
    CAT_POSE_SLOT_TIERS,
    VISIT_CAT_SCENE_VERSION,
)

_PUMP_IDLE_S = 0.25
_HANDOFF_POLL_S = 0.25
_VOICE_OFF_SEND_S = 1.0
_VOICE_OFF_PAGE_S = 2.5  # Bound the voice-off display write before releasing the private TTS chain.
_RENEW_RETRY_BASE_S = 5.0
_RENEW_RETRY_MAX_S = 60.0
_VOICE_STATUS_THROTTLE_S = 5.0
_INTERRUPT_MAIN_TURN_S = 3.0
_CLOSE_WAIT_S = VISIT_LEAVE_GAP_GRACE_S * 2 + 2.0
# Total VISIT_SHUTDOWN_BUDGET_S bounds every independently capped _SHUTDOWN_TASK_WAIT_S step by remaining total time.
# Cancel unmatched rooms immediately alongside archival, then wait at most _SHUTDOWN_ROOM_CANCEL_S afterward.
_SHUTDOWN_TASK_WAIT_S = 0.5
_JOURNAL_OPEN_MAX_S = 10.0
_SESSION_CLOSE_S = 5.0
_RESERVED_SEND_MAX_S = 10.0
_SEAL_MAX_S = 10.0
_DISPLAY_FLUSH_S = 2.0
_ENDED_AFTER_DISPLAY_S = 2.0  # Bound waiting for ended notifications queued behind stubborn display writes, then send best effort.
_ACCOUNT_RECORD_S = 3.0
_ACCOUNT_RETRY_DELAYS_S = (1.0, 5.0, 30.0, 120.0, 600.0)
_SHUTDOWN_ROOM_CANCEL_S = 1.0
_ACCOUNT_CHANGE_SEAL_WAIT_S = 30.0  # Maximum wait for active-visit upload archival before logout/account switching.
# Maximum account-bound replay push, checking account then writing; shorter than account-switch waits so it finishes or truncates before switches proceed.
_ACCOUNT_BOUND_PUSH_MAX_S = 10.0


# ═════════════════════════════════════════════════════════════════════
# Dependency injection.
# ═════════════════════════════════════════════════════════════════════


def _default_config_dir() -> Path:
    from utils.config_manager import get_config_manager

    return Path(get_config_manager().config_dir)


async def _default_settings() -> dict:
    from utils.preferences import aload_global_conversation_settings

    try:
        return dict(await aload_global_conversation_settings())
    except Exception as exc:  # noqa: BLE001 - Unreadable means defaults.
        logger.warning("visit: conversation settings unreadable: %s", type(exc).__name__)
        return {}


async def _default_blocklist(config_dir: Path):
    from main_logic.visit.limits import Blocklist

    return await Blocklist.aload(config_dir)


async def _default_create_session(name: str, side: str, *, instructions: str, lang: Optional[str]):
    from main_routers.visit_router.session_pool import create_visit_session

    return await create_visit_session(name, side, instructions=instructions, lang=lang)


@dataclass
class RuntimeDeps:
    """Everything a runtime reaches outside the process or the session manager (tests replace it)."""

    config_dir: Callable[[], Path] = _default_config_dir
    fetch_credentials: Callable[..., Awaitable[cr.VisitCredentials]] = cr.fetch_visit_credentials
    fetch_pubkeys: Callable[[], Awaitable[Any]] = cr.fetch_pubkeys
    load_blocklist: Callable[[Path], Awaitable[Any]] = _default_blocklist
    record_account: Callable[[str, str], Awaitable[Any]] = None  # type: ignore[assignment]
    cancel_room: Callable[..., Awaitable[Any]] = cr.cancel_visit_room
    settings: Callable[[], Awaitable[dict]] = _default_settings
    create_session: Callable[..., Awaitable[Any]] = _default_create_session
    character_context: Callable[[], Awaitable[Any]] = None  # type: ignore[assignment]
    memory_block: Callable[..., Awaitable[str]] = None  # type: ignore[assignment]
    commit_region: Callable[..., Awaitable[Any]] = None  # type: ignore[assignment]
    commit_summary: Callable[..., Awaitable[Any]] = None  # type: ignore[assignment]
    schedule_upload: Callable[[str], Any] = None  # type: ignore[assignment]
    rng: random.Random = field(default_factory=random.Random)
    reply_gap_s: tuple[float, float] = VISIT_REPLY_GAP_S
    human_reply_grace_s: float = VISIT_HUMAN_REPLY_GRACE_S

    def __post_init__(self) -> None:
        if self.record_account is None:
            from main_routers.visit_router.accounts import record_account_visit_uid

            self.record_account = record_account_visit_uid
        if self.character_context is None:
            from main_routers.visit_router.local_context import load_character_context

            self.character_context = load_character_context
        if self.memory_block is None:
            from main_logic.visit.memory_bridge import build_visit_memory_block

            self.memory_block = build_visit_memory_block
        if self.commit_region is None:
            from main_logic.visit.memory_commit import commit_visit_region

            self.commit_region = commit_visit_region
        if self.commit_summary is None:
            self.commit_summary = _default_commit_summary
        if self.schedule_upload is None:
            from main_routers.visit_router.transcript_upload import schedule_visit_retry

            self.schedule_upload = schedule_visit_retry


async def _default_commit_summary(spool: Any, *, family_names: Iterable[str]) -> Any:
    from config.visit_settings import VISIT_LAST_SUMMARY_MAX_TOKENS, VISIT_LLM_TIMEOUT_S
    from main_logic.visit import local_chars
    from main_logic.visit.memory_commit import commit_last_summary
    from main_routers.visit_router.llm import one_shot_llm

    llm = one_shot_llm(max_tokens=VISIT_LAST_SUMMARY_MAX_TOKENS, timeout=VISIT_LLM_TIMEOUT_S)
    return await commit_last_summary(spool, llm=llm, resolve_char_name=local_chars.resolve_char_name,
                                     family_names=family_names)


_deps: Optional[RuntimeDeps] = None


def runtime_deps() -> RuntimeDeps:
    """The dependencies new runtimes are built with (created lazily)."""
    global _deps
    if _deps is None:
        _deps = RuntimeDeps()
    return _deps


def set_runtime_deps(deps: Optional[RuntimeDeps]) -> None:
    """Replace the dependencies (tests); None restores the defaults on next use."""
    global _deps
    _deps = deps


# ═════════════════════════════════════════════════════════════════════
# Module-level registration.
# ═════════════════════════════════════════════════════════════════════

_runtimes: dict[str, "VisitRuntime"] = {}
"""character_name → the visit runtime of that character (one visit per character, OD-03)."""

_by_visit: dict[str, "VisitRuntime"] = {}
"""visit_id → runtime, while it is registered (``is_visit_live``)."""

_recent: dict[str, "VisitRuntime"] = {}
"""visit_id → ended runtime kept ``VISIT_TRANSCRIPT_MEMORY_TTL_S`` for ``GET /transcript`` (memory off)."""

_visit_bg_tasks: dict[str, set[asyncio.Task]] = {}
"""character_uid → background writes of finished visits (rename / delete guard, §3.2.6 item 22)."""


def get_runtime(character_name: str) -> Optional["VisitRuntime"]:
    """The runtime of ``character_name`` (active or still running its exit flow), or None."""
    return _runtimes.get(str(character_name or ""))


def live_runtimes() -> list["VisitRuntime"]:
    """Every registered runtime (one per visiting character), in registration order."""
    return list(_runtimes.values())


def active_host_visit_ids() -> list[str]:
    """Host rooms with a verified peer, to keep during a bulk invitation reset."""
    active: list[str] = []
    for rt in live_runtimes():
        if getattr(rt, "side", None) != "host":
            continue
        if getattr(rt, "peer", None) is None:
            continue
        visit_id = getattr(rt, "visit_id", None)
        if isinstance(visit_id, str) and visit_id and visit_id not in active:
            active.append(visit_id)
    return active


def end_visits_disabled() -> int:
    """``visitEnabled`` was switched off: end every live visit now (``visit_disabled``, design §3.7.6).

    A hard end with the fixed farewell line, no natural wrap-up. Visits
    already running their exit flow are left alone. Returns how many were
    ended.
    """
    global _disabled_gen
    _disabled_gen += 1  # In-flight start_visit checks this after waking and skips registration.
    return sum(1 for rt in live_runtimes() if rt.request_finalize("visit_disabled"))


async def reset_pending_host_invites_for_desktop_restart(timeout: float = 5.0) -> int:
    """End unused host invitations when a new Electron process takes over.

    A renderer reload inside one desktop process must keep its invitation, but
    the desktop app can restart while reusing an already-running backend.  In
    that case startup recovery does not run, so the new ``desktop_run_id`` on
    ``visit_bind`` is the process boundary that invalidates pending codes.
    """
    pending = [
        rt for rt in live_runtimes()
        if rt.side == "host" and rt.peer is None
        and rt.phase in (PHASE_PENDING, PHASE_INVITE_READY)
    ]
    exits: list[asyncio.Task] = []
    reset = 0
    for rt in pending:
        if rt.request_finalize("route_end"):
            reset += 1
        if rt.exit_task is not None and not rt.exit_task.done():
            exits.append(rt.exit_task)
    if exits:
        await asyncio.wait(exits, timeout=max(0.0, timeout))
    return reset


def apply_voice_setting(enabled: bool) -> int:
    """``visitVoiceEnabled`` was saved: live visits use it from their next line (design §3.7.6).

    Pushed by the settings save instead of re-read before each line, so the
    reply runner keeps no await between its admission check and taking the
    line; the home-coming line and debrief summary follow it as well. The
    one-way TTS fallback (``voice.fallen_back``) is kept. The voice audio
    tracks follow at once (OD-15 v4): an active model visit sends a fresh
    ``media`` snapshot so the transport page stops / resumes sending and
    playing neko audio. Cat scenes and ending visits have no audio track.
    Returns how many runtimes were updated.
    """
    runtimes = live_runtimes()
    for rt in runtimes:
        changed = rt.voice.enabled != bool(enabled)
        rt.voice.enabled = bool(enabled)
        if (changed and rt.ready_exchanged and not rt.cat_scene_requested
                and not rt.finalizing):
            rt.spawn(rt.send_media(), name="voice-media")
    return len(runtimes)


def get_runtime_by_visit(visit_id: str) -> Optional["VisitRuntime"]:
    return _by_visit.get(visit_id)


def _prune_recent(now: float) -> None:
    # Release unqueried visits too, since they hold transcripts/sessions/managers.
    for visit_id, rt in list(_recent.items()):
        if rt.ended_at_mono is None or now - rt.ended_at_mono > VISIT_TRANSCRIPT_MEMORY_TTL_S:
            del _recent[visit_id]


def recent_runtime(visit_id: str, *, now: Optional[float] = None) -> Optional["VisitRuntime"]:
    """A runtime that ended less than ``VISIT_TRANSCRIPT_MEMORY_TTL_S`` ago (its memory transcript)."""
    rt = _recent.get(visit_id)
    if rt is None:
        return None
    now = time.monotonic() if now is None else now
    if rt.ended_at_mono is None or now - rt.ended_at_mono > VISIT_TRANSCRIPT_MEMORY_TTL_S:
        _recent.pop(visit_id, None)
        return None
    return rt


def is_visit_live(visit_id: str) -> bool:
    """Whether a runtime of this process still owns ``visit_id`` (recovery / uploads skip it)."""
    return visit_id in _by_visit


def is_visit_route_active(character_name: str) -> bool:
    """Registry ``is_active``: the visit owns the character's input.

    False from ``ending`` on, but only once the takeover is released: until
    then ordinary chat would run with its output suppressed, so the visit
    keeps the input and refuses it.
    """
    rt = _runtimes.get(str(character_name or ""))
    if rt is None:
        return False
    return rt.phase not in (PHASE_ENDING, PHASE_ENDED) or rt.takeover_token is not None


def is_visit_route_locked(character_name: str) -> bool:
    """Registry ``is_locked``: the slot is taken until the exit flow completed.

    Also true for a reservation whose runtime is not registered yet
    (``start_visit`` between the slot and the runtime), so a second start of
    the same character is refused instead of replacing the slot.
    """
    name = str(character_name or "")
    if name in _runtimes or get_visit_route_state(name) is not None:
        return True
    lease = get_takeover_lease_registry().get_exclusive_lease(name, kind=TakeoverKind.VISIT)
    return lease is not None and lease.is_locked


def _character_uid_of(character_name: str) -> Optional[str]:
    rt = _runtimes.get(str(character_name or ""))
    if rt is not None:
        return rt.character_uid
    return _uid_by_name.get(str(character_name or ""))


_uid_by_name: dict[str, str] = {}
"""Last known ``character_uid`` of a name that started a visit (background-task lookup by name)."""

_resolving_names: set[object] = set()
"""Background tasks whose character name is still being resolved (the lifecycle guard is conservative)."""

_pending_visits: dict[tuple[str, str], Path] = {}
"""``(visit_id, side)`` between the slot reservation and the runtime registration (``start_visit``),
with the config dir their files will live in."""

_stop_gen = 0
"""Bumped by ``stop_all``: a ``start_visit`` that was still awaiting when it ran does not register."""

_stopping = False
"""True while ``stop_all`` runs: a ``start_visit`` arriving meanwhile is refused (it would not be stopped)."""

_account_changes = 0
"""Community logouts / account switches in progress (:func:`account_change`): no visit is admitted."""

_account_gen = 0
"""Bumped when an account change starts: a ``start_visit`` that was awaiting meanwhile does not register."""

_disabled_gen = 0
"""Bumped by :func:`end_visits_disabled`: a ``start_visit`` still awaiting when the user switched visits off
does not register (it is not in ``_runtimes`` yet, so ending live visits cannot reach it)."""

_account_change_lock: Optional[tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = None
"""Serializes account changes (created per event loop: a lock binds to the loop that first waits on it)."""


def account_epoch() -> Optional[int]:
    """The account-change generation, or None while a logout / account switch is in progress.

    Every logout / switch (:func:`account_change`) bumps it, so two equal
    readings around an await prove no account change happened in between
    (an A→B→A switch included).
    """
    return None if _account_changes else _account_gen


def _account_change_mutex() -> asyncio.Lock:
    global _account_change_lock
    loop = asyncio.get_running_loop()
    if _account_change_lock is None or _account_change_lock[0] is not loop:
        _account_change_lock = (loop, asyncio.Lock())
    return _account_change_lock[1]


def has_visit_background_tasks(character_name: str) -> bool:
    """Registry ``has_background_tasks``: this character's visit background writes are running."""
    if _resolving_names:
        # Background tasks not yet associated with names, from startup backfill, conservatively block rename/delete briefly.
        return True
    uid = _character_uid_of(character_name)
    tasks = _visit_bg_tasks.get(uid) if uid else None
    return bool(tasks and any(not t.done() for t in tasks))


async def _remember_name(character_uid: str) -> None:
    # Guards query names; backfill tasks have UIDs only, so resolve current names even for characters never visited in this process.
    # Resolve every time: idle-time renames invalidate old mappings.
    try:
        from main_logic.visit import local_chars

        name = await local_chars.resolve_char_name(character_uid)
    except Exception:  # noqa: BLE001 - Unknown names register by UID only.
        return
    if not name:
        return
    for old, uid in list(_uid_by_name.items()):
        if uid == character_uid and old != name:
            del _uid_by_name[old]
    _uid_by_name[name] = character_uid


async def _remember_name_strict(character_uid: str) -> None:
    """Like :func:`_remember_name`, but a config read failure raises (the clearing guard fails closed).

    A guard registered only under the uid would not block a rename of the
    character's current name, so it must not be entered without one; a
    deleted character (no current name) has nothing left to protect.
    """
    from main_logic.visit import local_chars

    name = await local_chars.resolve_char_name(character_uid)
    if not name:
        return
    for old, uid in list(_uid_by_name.items()):
        if uid == character_uid and old != name:
            del _uid_by_name[old]
    _uid_by_name[name] = character_uid


def spawn_visit_background(character_uid: str, factory: Callable[[], Awaitable[Any]]) -> asyncio.Task:
    """Run a visit background write registered under ``character_uid`` until it finishes.

    The ``spawn_background`` callback of PR-08 recovery and of the finalize
    flow (digest, last summary): rename / delete of the character stay
    refused while any of them runs (the character's current name is looked
    up first, so a task spawned by recovery is found by name as well).
    """
    bucket = _visit_bg_tasks.setdefault(character_uid, set())

    async def run() -> Any:
        try:
            try:
                await _remember_name(character_uid)
            finally:
                _resolving_names.discard(token)
            return await factory()
        finally:
            bucket.discard(task)
            if not bucket:
                _visit_bg_tasks.pop(character_uid, None)

    token = object()
    _resolving_names.add(token)
    task = asyncio.ensure_future(run())
    bucket.add(task)
    return task


@contextlib.asynccontextmanager
async def hold_character_lifecycle(character_uids: Iterable[str]):
    """``lifecycle_guard`` of the clearing endpoints: rename / delete of these characters answer 400 while held.

    Entered under the character-config mutation lock (the one rename and
    delete run under), so a rename already in progress finishes first and
    the clearing then re-reads the new name; once entered, the characters
    count as having visit background work (``is_character_lifecycle_locked``).
    """
    from utils.character_memory import character_config_mutation_lock

    held = asyncio.get_running_loop().create_future()
    buckets: list[tuple[str, set]] = []
    try:
        async with character_config_mutation_lock:
            for uid in sorted({str(u) for u in character_uids if u}):
                await _remember_name_strict(uid)
                bucket = _visit_bg_tasks.setdefault(uid, set())
                bucket.add(held)
                buckets.append((uid, bucket))
        yield
    finally:
        if not held.done():
            held.set_result(None)
        for uid, bucket in buckets:
            bucket.discard(held)
            if not bucket and _visit_bg_tasks.get(uid) is bucket:
                _visit_bg_tasks.pop(uid, None)


def current_instance(character_name: str) -> Optional[str]:
    """Registry ``current_instance``: the visit id owning the character."""
    rt = _runtimes.get(str(character_name or ""))
    return f"visit:{rt.visit_id}" if rt is not None else None


def _register(rt: "VisitRuntime") -> None:
    _runtimes[rt.lanlan_name] = rt
    # Keep first registration: another local character redeeming a local invitation gets Servers self_invite rejection;
    # before rejection it must not replace the ongoing visit.
    _by_visit.setdefault(rt.visit_id, rt)
    if rt.character_uid:
        _uid_by_name[rt.lanlan_name] = rt.character_uid


def _unregister(rt: "VisitRuntime") -> None:
    if _runtimes.get(rt.lanlan_name) is rt:
        del _runtimes[rt.lanlan_name]
    if _by_visit.get(rt.visit_id) is rt:
        del _by_visit[rt.visit_id]
        other = next((r for r in _runtimes.values() if r.visit_id == rt.visit_id), None)
        if other is not None:
            _by_visit[rt.visit_id] = other


def _reset_for_tests() -> None:
    for task in list(_detached):
        task.cancel()
    _detached.clear()
    for task in list(_room_cancels) + list(_outbox_cleanups):
        task.cancel()
    _room_cancels.clear()
    _outbox_cleanups.clear()
    _awaited_writes.clear()
    global _account_changes, _account_gen, _account_change_lock, _disabled_gen
    _account_changes = 0
    _account_gen = 0
    _disabled_gen = 0
    _account_change_lock = None
    _credential_requests.clear()
    _account_bound_pushes.clear()
    _runtimes.clear()
    _pending_visits.clear()
    _resolving_names.clear()
    _by_visit.clear()
    _recent.clear()
    _visit_bg_tasks.clear()
    _uid_by_name.clear()
    inbox_handoff._reset_for_tests()
    set_runtime_deps(None)


# ═════════════════════════════════════════════════════════════════════
# Transport sessions.
# ═════════════════════════════════════════════════════════════════════


class _Transport(VisitTransportSession):
    """The runtime's side of the transport WS (``VisitTransportSession``)."""

    def __init__(self, rt: "VisitRuntime") -> None:
        super().__init__(visit_id=rt.visit_id, side=rt.side, character_name=rt.lanlan_name,
                         liveness=rt.liveness, outbox=rt.outbox)
        self._rt = rt

    async def on_preflight(self, caps: dict) -> None:
        await self._rt.on_preflight(caps)

    async def issue_credentials(self) -> Optional[dict]:
        return await self._rt.issue_credentials()

    async def on_sdk_caps(self, caps: dict) -> None:
        await self._rt.on_sdk_caps(caps)

    async def on_state(self, msg: dict) -> None:
        await self._rt.on_transport_state(msg)

    async def on_recv(self, *, from_vid: str, cmd: int, payload: dict, nbytes: int) -> None:
        await self._rt.on_recv(from_vid=from_vid, cmd=cmd, payload=payload, nbytes=nbytes)

    def media_snapshot(self) -> dict:
        return self._rt.media_snapshot()

    async def on_stats(self, msg: dict) -> None:
        self._rt.on_transport_stats(msg)

    def on_page_lost(self, now: float) -> None:
        super().on_page_lost(now)
        self._rt.on_page_gone()
        self._rt.kick()

    def on_page_attached(self, now: float) -> None:
        super().on_page_attached(now)
        # Replaced connections' finally no longer reports page_lost; invalidate their residue too.
        self._rt.on_page_gone()

    def on_page_rejoined(self, now: float) -> None:
        super().on_page_rejoined(now)
        self._rt.reconnects += 1
        self._rt.kick()

    def now(self) -> float:
        return self._rt.clock()

    def on_frame_sent(self, frame: Any) -> None:
        self._rt.on_frame_sent(frame)


# ═════════════════════════════════════════════════════════════════════
# Runtime.
# ═════════════════════════════════════════════════════════════════════

_vp8_next_visit = False
"""``stats.softenc_overloaded`` seen: the next LiveKit visit publishes vp8 (``VISIT_VP9_CPU_FALLBACK``)."""


_detached: set[asyncio.Task] = set()
"""Tasks that outlive their runtime (the inbox handoff); kept referenced until done."""

_room_cancels: set[asyncio.Task] = set()
"""Room cancellation requests still in flight (they may outlive their runtime)."""

_awaited_writes: set[asyncio.Future] = set()
"""Thread-pool writes ``stop_all`` waits for (bounded) but never cancels: cancelling the asyncio wrapper
would also cancel a job still queued on the single writer thread (the upload seal would never be written)."""

_outbox_cleanups: set[asyncio.Future] = set()
"""Outbox cleanups (finish writes, delete the ``.outbox.jsonl`` with text bodies) still running after teardown."""


async def _retry_record_account(deps: "RuntimeDeps", account: Any, visit_uid: Any, visit_id: str) -> None:
    """Keep writing the account map in the background until it lands.

    Backs off along ``_ACCOUNT_RETRY_DELAYS_S``, then keeps the last interval
    (the map is idempotent; the process exit ends it).
    """
    attempt = 0
    while True:
        delays = _ACCOUNT_RETRY_DELAYS_S
        await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
        attempt += 1
        try:
            await asyncio.wait_for(deps.record_account(account, visit_uid), _ACCOUNT_RECORD_S * 4)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("visit %s: account mapping retry failed: %r", visit_id[:6], exc)


def _detach(coro: Awaitable[Any]) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    _detached.add(task)
    task.add_done_callback(_detached.discard)
    return task


def _stopped_since(gen: Optional[int]) -> bool:
    """``stop_all`` ran (or is running) since ``gen`` was read from ``_stop_gen``."""
    return _stopping or (gen is not None and gen != _stop_gen)


def _keep_detached(task: asyncio.Future) -> None:
    """Track an already running task that outlives its runtime (``stop_all`` cancels it too)."""
    _detached.add(task)
    task.add_done_callback(_detached.discard)


def _make_inbox() -> Any:
    from main_logic.watch_together.live import LiveInbox

    return LiveInbox()


# ═════════════════════════════════════════════════════════════════════
# Start / join (called by the HTTP layer in C3a-3b).
# ═════════════════════════════════════════════════════════════════════


class VisitRefused(Exception):
    """Synchronous refusal of a room / join request: ``(status, body)`` for the HTTP layer."""

    def __init__(self, status: int, body: dict) -> None:
        super().__init__(body.get("code") or body.get("reason"))
        self.status = status
        self.body = body


VISIT_SWITCH_OFF = "VISIT_DISABLED"
"""409 code of a room / join while the user's ``visitEnabled`` setting is off (design §3.7.6)."""


async def visit_switch_refusal(deps: Optional[RuntimeDeps] = None) -> Optional[VisitRefused]:
    """The refusal of a room / join while ``visitEnabled`` is off, else None.

    Read once per request from the conversation settings; settings that cannot
    be read fall back to the default (off), so an unreadable file refuses.
    """
    settings = await (deps or runtime_deps()).settings()
    if settings.get("visitEnabled", VISIT_ENABLED_DEFAULT) is True:
        return None
    return VisitRefused(409, {"code": VISIT_SWITCH_OFF, "reason": "visit_disabled"})


async def start_visit(
    character_name: str,
    side: str,
    *,
    crop: str = VISIT_CROP_DEFAULT,
    cat_asset: str = "dev_neko",
    invite_code: Optional[str] = None,
    target_user_id: Optional[str] = None,
    direct: bool = False,
    cat_scene: bool = False,
    visit_id: Optional[str] = None,
    host: Optional[VisitHost] = None,
    deps: Optional[RuntimeDeps] = None,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
) -> "VisitRuntime":
    """Admit and start one side of a visit; raises :class:`VisitRefused` for the synchronous answers.

    Order (design §3.2.1): persona gate, then the route lock checked once and
    the slot reserved right after it with no await in between (a reservation
    makes the lock true), then the preconditions that do not depend on it
    (voice session, goodbye silence, hot swap, local login, banned cache). Everything after this returns (capability gate,
    Servers, takeover) runs on the transport events and the sweep.
    """
    from main_routers.visit_router.persona import persona_gate
    from utils.external_route_registry import is_external_route_locked

    name = str(character_name or "")
    allow_goodbye_silent = bool(VISIT_CAT_SCENE_ENABLED and cat_scene is True)
    if side not in ("host", "guest"):
        raise ValueError("side must be 'host' or 'guest'")
    stop_gen = _stop_gen
    account_gen = _account_gen
    disabled_gen = _disabled_gen
    if _account_changes:
        raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "account_change"})
    # The user's visitEnabled switch is off: reject all invites and outbound visits (§3.7.6); check before the persona gate to avoid regenerating the persona.
    switch_off = await visit_switch_refusal(deps)
    if switch_off is not None:
        raise switch_off
    gate = await persona_gate(name)
    if not gate.ok:
        raise VisitRefused(409, {"code": "VISIT_PERSONA_UNREVIEWED", "state": gate.state})
    host = host or ManagerHost.for_character(name)
    if host is None:
        raise VisitRefused(409, {"reason": "busy"})
    vid = visit_id or secrets.token_urlsafe(16)
    # No await between checking the lock and reserving it: reserve immediately so other routes cannot intervene; it is necessarily true afterward and must not be checked again.
    if is_external_route_locked(name) or get_takeover_lease_registry().is_locked(name):
        reason = "already_visiting" if is_visit_route_locked(name) else "route_owned"
        raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": reason})
    key = (vid, side)
    if key in _pending_visits or any(r.visit_id == vid and r.side == side for r in _runtimes.values()):
        # Lock per role: another role entering the same side of the same visit (the same invite) must not replace its registry entry.
        raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "visit_in_progress"})
    config_dir = Path((deps or runtime_deps()).config_dir())
    if (any(pending[0] == vid and pdir == config_dir for pending, pdir in _pending_visits.items())
            or any(r.visit_id == vid and r.config_dir == config_dir for r in _runtimes.values())):
        # This machine already runs the other side of this visit with files in the same config directory: both sides name their spool / state / upload stream / outbox only by
        # visit_id and would overwrite each other. Servers already rejects redeeming this machine's invite with the same account as self_invite; if the desktop switches
        # community accounts midway, Servers cannot catch it, so reject locally for the same reason (with the same message as Servers).
        status, body = cr.VisitInviteInvalid("self_invite").to_local_error()
        raise VisitRefused(status, body)
    try:
        lease = get_takeover_lease_registry().acquire(
            name,
            TakeoverKind.VISIT,
            owner_id=vid,
            phase=LeasePhase.RESERVED,
            allow_same_kind_supersede=False,
        )
    except TakeoverConflictError as exc:
        reason = "already_visiting" if exc.blocking_kind is TakeoverKind.VISIT else "route_owned"
        raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": reason}) from exc
    try:
        slot = activate_visit_route(name, phase=PHASE_PENDING, visit_id=vid)
        if isinstance(slot, dict) and "state" not in lease.payload:
            lease.payload["state"] = slot
    except BaseException:
        lease.release()
        raise
    _pending_visits[key] = config_dir
    try:
        failure = (host.precondition_failure(allow_goodbye_silent=True)
                   if allow_goodbye_silent else host.precondition_failure())
        if failure is not None:
            raise VisitRefused(409, {"reason": failure})
        account = await _local_account()
        if not lease.is_live:
            raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "route_owned"})
        if _account_gen != account_gen or _account_changes:
            # Logout / account switching began during entry: this visit would run under a nonexistent / different user's account, so do not register it.
            raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "account_change"})
        if _stop_gen != stop_gen or _stopping:
            # stop_all ran / is running during entry (it sees only registered runtimes): do not register or start transport.
            raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "shutdown"})
        if _disabled_gen != disabled_gen:
            # The user disabled visits in settings during entry (the disable hook only ends registered runtimes): do not register.
            raise VisitRefused(409, {"code": "VISIT_E_BUSY", "reason": "visit_disabled"})
        # While checking the account (before runtime registration and visit input ownership), a voice session / hot switch may have started and replaced the manager: check again.
        if not host.is_current():
            raise VisitRefused(409, {"reason": "busy"})
        failure = (host.precondition_failure(allow_goodbye_silent=True)
                   if allow_goodbye_silent else host.precondition_failure())
        if failure is not None:
            raise VisitRefused(409, {"reason": failure})
        if account is None:
            raise VisitRefused(409, {"code": "VISIT_LOGIN_REQUIRED"})
        if cr.banned_recently(account):
            raise VisitRefused(403, {"code": "VISIT_BANNED"})
        rt = VisitRuntime(
            character_name=name, side=side, visit_id=vid, host=host, character_uid=gate.character_uid or "",
            persona_text=gate.text or "", crop=crop, cat_asset=cat_asset, invite_code=invite_code,
            target_user_id=target_user_id, direct=direct, cat_scene=cat_scene, deps=deps,
            clock=clock, wall=wall,
        )
    except BaseException:
        _pending_visits.pop(key, None)
        if get_visit_route_state(name) is slot:
            finalize_visit_route_state(name)
        lease.release()
        raise
    rt.slot = slot
    rt.takeover_lease = lease
    rt.admitted_account = account
    rt.admitted_epoch = account_gen
    rt.start()
    _pending_visits.pop(key, None)
    return rt


async def _local_account() -> Optional[str]:
    from main_routers.visit_router.accounts import local_account

    try:
        return await local_account()
    except Exception:  # noqa: BLE001 - Treat unreadable local login state as logged out.
        return None


# ═════════════════════════════════════════════════════════════════════
# Registry entry point.
# ═════════════════════════════════════════════════════════════════════


async def route_stream_message(character_name: str, message: dict) -> bool:
    from main_routers.visit_router import display_socket
    from utils.visit_route_state import DISPLAY_SOCKET_CONNECTION

    rt = _runtimes.get(str(character_name or ""))
    if rt is None or not is_visit_route_active(character_name):
        return False
    origin = DISPLAY_SOCKET_CONNECTION.get()
    if origin is not None and not display_socket.is_bound(origin):
        # From a display socket without visit_bind (the route changed to visits during dispatch): swallow it and send the unauthorized notice back to the originating
        # connection (not the current mgr.websocket), without speaking for the relative.
        request_id = message.get("request_id") if isinstance(message, dict) else None
        await display_socket.refuse(origin, request_id)
        return True
    return await rt.on_stream_message(message)


async def on_start_session(character_name: str, message: dict) -> bool:
    rt = _runtimes.get(str(character_name or ""))
    if rt is None or not is_visit_route_active(character_name):
        return False
    return await rt.on_start_session(message)


async def route_voice_transcript(character_name: str, transcript: str, **_kwargs: Any) -> bool:
    rt = _runtimes.get(str(character_name or ""))
    if rt is None or not is_visit_route_active(character_name):
        return False
    await rt._voice_unavailable()
    return True


async def on_page_signal(character_name: str, message: dict) -> bool:
    """``visit_speech_progress`` (§4.5): a line of a live visit, or a finished visit's handoff segment."""
    if not isinstance(message, dict):
        return False
    speech_id = message.get("speech_id")
    if not isinstance(speech_id, str) or not speech_id:
        return False
    ended = message.get("ended") is True
    final = message.get("final")
    if ended and not isinstance(final, bool):
        return False
    played = message.get("played_ms")
    played_ms = played if isinstance(played, int) and not isinstance(played, bool) and played >= 0 else 0
    rt = _runtimes.get(str(character_name or ""))
    if rt is not None and rt.speech_router.route(speech_id, played_ms=played_ms, ended=ended,
                                                 final=bool(final)):
        return True
    return inbox_handoff.route_progress(speech_id, ended=ended, final=bool(final))


async def finalize_for_character(character_name: str) -> int:
    """Character switch: finalize and only wait for the state flip (not the exit flow)."""
    rt = _runtimes.get(str(character_name or ""))
    if rt is None:
        return 0
    return 1 if rt.request_finalize("character_switch") else 0


async def end_visit(character_name: str, visit_id: str, reason: str) -> tuple[int, dict]:
    """``POST /route/end``: ``recall`` starts the natural wrap-up, ``route_end`` ends now."""
    rt = _runtimes.get(str(character_name or ""))
    if rt is None or rt.visit_id != visit_id:
        return 404, {"error": "unknown_visit"}
    if reason == "recall":
        if rt.room is None or rt.phase in WAITING_PHASES:
            # Chat has not started: recalling directly ends the visit.
            started = rt.request_finalize("recall")
            return 200, {"ok": True, "mode": "finalize", "exit_task_started": started}
        if rt.room.phase != "active" or rt.finalizing:
            return 409, {"code": "VISIT_RECALL_ALREADY"}
        rt.apply_effects(rt.room.on_local_recall(rt.clock()))
        return 200, {"ok": True, "mode": "wrap_up", "exit_task_started": False}
    started = rt.request_finalize("route_end")
    return 200, {"ok": True, "mode": "finalize", "exit_task_started": started}


def cancel_background_writes() -> int:
    """Startup rollback: cancel every registered visit background write (digest / summary); returns how many."""
    tasks = [t for bucket in list(_visit_bg_tasks.values()) for t in list(bucket) if not t.done()]
    for task in tasks:
        task.cancel()
    return len(tasks)


@asynccontextmanager
async def account_change(
    timeout: float = _ACCOUNT_CHANGE_SEAL_WAIT_S,
    *,
    ends_visits: Optional[Callable[[], Awaitable[bool]]] = None,
):
    """Hold across a community logout / account switch: no visit is admitted, live ones end first.

    On entry the admission fence goes up (a start already past its account
    lookup is refused as well), then every live visit is ended and its
    upload seal awaited (:func:`end_visits_for_account_change`); the caller
    changes the credentials inside the block. Account changes run one at a
    time (the fence goes up before queuing). ``ends_visits()`` (asked once
    the fence is up, so no visit is admitted while it decides) can keep live
    visits running, e.g. for a re-login as the same account. Ending visits
    never raises.
    """
    global _account_changes, _account_gen
    _account_changes += 1
    _account_gen += 1
    try:
        # Raise the admission gate before queuing: while an earlier change waits for a visit to seal, that visit may already have unregistered from _runtimes,
        # letting a later change see an empty registry and replace credentials first. Serialize account changes.
        async with _account_change_mutex():
            if (_runtimes or _seals_in_background()) and (ends_visits is None or await ends_visits()):
                try:
                    await end_visits_for_account_change(timeout)
                except Exception as exc:  # noqa: BLE001 - Cleanup failure must not block logout / login; startup recovers unsealed visits.
                    logger.warning("visit: ending live visits before the account change failed: %r", exc)
            # In-flight credential requests (the visit may be unregistered while requests remain in the background) must still read the old account session: await them before changing it.
            await _settle_in_flight(_credential_requests, timeout, "credential requests")
            # Let recap pushes that already verified the account finish too, preventing account changes between verification and writing.
            # Wait at least the push timeout (even if the caller supplied a shorter timeout): on release, all pushes have finished or been cut off.
            await _settle_in_flight(_account_bound_pushes, max(timeout, _ACCOUNT_BOUND_PUSH_MAX_S + 1.0),
                                    "debrief pushes")
            yield
    finally:
        _account_changes -= 1


_credential_requests: set[asyncio.Future] = set()
"""Servers credential requests in flight: an account change waits for them before the session changes."""

_account_bound_pushes: set[asyncio.Future] = set()
"""Debrief pushes in flight (:func:`hold_account_for_push`): an account change waits for them before the session changes."""


@asynccontextmanager
async def hold_account_for_push():
    """Yield whether a push bound to the signed-in account may go out; keep the account from changing until it ends.

    Yields False while a logout / account switch is in progress (the caller
    skips the push; bind replays it to the account that owns the visit).
    Otherwise the push checks the account and writes inside the block, and
    :func:`account_change` waits for it before the session changes, so no
    switch lands between the check and the write. The block is cut off
    (``TimeoutError``) after ``_ACCOUNT_BOUND_PUSH_MAX_S``, shorter than
    that wait: a push never writes after the credentials changed.
    """
    if _account_changes:
        yield False
        return
    held = asyncio.get_running_loop().create_future()
    _account_bound_pushes.add(held)
    try:
        async with asyncio.timeout(_ACCOUNT_BOUND_PUSH_MAX_S):
            yield True
    finally:
        if not held.done():
            held.set_result(None)
        _account_bound_pushes.discard(held)


async def _settle_in_flight(futures: set[asyncio.Future], timeout: float, what: str) -> None:
    """Wait (bounded) for the in-flight ``futures`` an account change must not overtake; never cancels them."""
    pending = [f for f in futures if not f.done()]
    if not pending:
        return
    # Wait without cancelling: once sent, cancelling a credential request cannot undo issuance on Servers (or the redeemed invite code);
    # recap pushes are bounded by their own timeout (hold_account_for_push), so do not cancel those here either.
    _done, still = await asyncio.wait(pending, timeout=max(0.0, timeout))
    if still:
        logger.warning("visit: account change proceeds with %d %s still in flight after %.0fs",
                       len(still), what, timeout)


def _seals_in_background() -> list["VisitRuntime"]:
    """Recently ended runtimes whose upload seal is still being written."""
    return [rt for rt in list(_recent.values()) if rt.seal_pending()]


async def end_visits_for_account_change(timeout: float = _ACCOUNT_CHANGE_SEAL_WAIT_S) -> int:
    """Community logout / account switch: ``route_end`` every live visit, wait until each sealed its upload.

    The upload file names the account the visit ran under; the local login
    state is cleared or replaced only after that (bounded by ``timeout``,
    shared by all visits). Returns how many visits were ended.
    """
    runtimes = list(_runtimes.values())
    ended = 0
    for rt in runtimes:
        if rt.request_finalize("route_end"):
            ended += 1
    # Also await visits just unregistered whose seals are still being written in the background (exit exceeded its seal deadline): they are no longer in _runtimes.
    runtimes += [rt for rt in _seals_in_background() if rt not in runtimes]
    if runtimes:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        results = await asyncio.gather(*(rt.wait_upload_sealed(max(0.0, deadline - loop.time()))
                                         for rt in runtimes), return_exceptions=True)
        if not all(result is True for result in results):
            logger.warning("visit: account change went ahead before every upload was sealed")
    return ended


async def stop_all(reason: str = "shutdown") -> None:
    """Shutdown hook (PR-09b, within ``VISIT_SHUTDOWN_BUDGET_S``): files first, never a ``leave``."""
    global _stop_gen, _stopping
    _stop_gen += 1  # In-flight start_visit checks this after waking and skips registration.
    _stopping = True  # Reject new entries arriving while stop_all runs too.
    loop = asyncio.get_running_loop()
    budget_end = loop.time() + VISIT_SHUTDOWN_BUDGET_S
    try:
        runtimes = list(_runtimes.values())
        # Room-cancellation requests from dismantled visits (invite code and quota): wait with a deadline in parallel with visit shutdown, cancelling only at the deadline,
        # without adding another wait after shutdown.
        # Exclude requests from visits still registered: their shutdown() awaits them under its own rules (minimum duration).
        owned = {rt._room_cancel_task for rt in runtimes}
        orphans = [t for t in _room_cancels if not t.done() and t not in owned]
        # Also wait with a deadline for unfinished outbox cleanup from dismantled visits (removing body-containing .outbox.jsonl), cancelling only at the deadline:
        # cancelling first interrupts flush and leaves the file until next startup.
        orphans += [t for t in _outbox_cleanups if not t.done()]
        # Thread-pool disk writes (upload sealing): wait with a deadline without cancellation (cancelling would remove a queued write).
        writes = [t for t in _awaited_writes if not t.done()]

        async def settle_orphan_cancels() -> None:
            if orphans or writes:
                await asyncio.wait(orphans + writes, timeout=_SHUTDOWN_ROOM_CANCEL_S)
                for task in orphans:
                    task.cancel()

        results = await asyncio.gather(*(rt.shutdown() for rt in runtimes), settle_orphan_cancels(),
                                       return_exceptions=True)
        for rt, result in zip(runtimes, results):
            if isinstance(result, BaseException):
                # This visit was not sealed / finalized; leave it for startup recovery and at least log which visit failed and why.
                logger.error("visit %s: shutdown failed: %r", rt.visit_id[:6], result, exc_info=result)
        # Stop background tasks detached from runtimes (account-map updates, handback callbacks, sessions not fully closed) too, rather than leaving them to loop destruction.
        # Also stop per-role registered background writes (digest, final summary, deferred spool cleanup, startup recovery); recover unfinished writes on next startup.
        # Cancel and then wait with a deadline for unfinished room-cancellation requests too (a visit's shutdown() failed before its own cancellation wait).
        # (On the normal path they have all finished by now.)
        detached = [t for t in _detached if not t.done()]
        detached += [t for bucket in list(_visit_bg_tasks.values()) for t in list(bucket) if not t.done()]
        detached += [t for t in _room_cancels if not t.done()]
        # Outbox cleanup in the initial snapshot has already been awaited and cancelled: wait with a deadline for any tasks still running too.
        detached += [t for t in orphans if not t.done() and t in _outbox_cleanups]
        # Outbox cleanup registered during shutdown (by each visit's shutdown()) gets the same bounded wait before cancellation as the initial batch;
        # cancelling first interrupts flush, leaving the body-containing .outbox.jsonl until next startup.
        late_cleanups = [t for t in _outbox_cleanups if not t.done() and t not in orphans]
        # Tasks abandoned after the deadline for interrupting the main session (registered by ManagerHost).
        from main_routers.visit_router import host_port as _host_port

        detached += _host_port.abandoned_interrupts()
        # Connection-close tasks started when unregistering transport (including visits unregistered during shutdown): backpressure may leave them waiting for the send lock and close frame.
        from main_routers.visit_router import transport_ws as _transport_ws

        detached += _transport_ws.pending_close_tasks()
        for task in detached:
            task.cancel()
        # Thread-pool disk writes registered during shutdown (upload sealing started in each visit's shutdown()) were absent from the initial snapshot; also wait without cancelling,
        # using only the remaining total shutdown budget (each visit has already waited once).
        late_writes = [t for t in _awaited_writes if not t.done() and t not in writes]
        # Cap both waits at the remaining total shutdown budget: do not wait further if visit shutdown() calls have consumed it.
        left = max(0.0, min(_SHUTDOWN_TASK_WAIT_S, budget_end - loop.time()))
        waits = []
        if detached:
            waits.append(asyncio.wait(detached, timeout=left))
        if late_writes or late_cleanups:
            waits.append(asyncio.wait(late_writes + late_cleanups, timeout=left))
        if waits:
            await asyncio.gather(*waits)
        stuck = [t for t in late_cleanups if not t.done()]
        for task in stuck:
            task.cancel()
        if stuck:
            # As with the initial batch, allow cancellation handling after cancelling (cap at the remaining budget, but yield at least once even when exhausted).
            await asyncio.wait(stuck, timeout=max(0.0, budget_end - loop.time()))
    finally:
        _stop_gen += 1  # Entry started during stop_all and woke after it finished: the generation changed, so do not register it either.
        _stopping = False


async def visit_sweep_loop() -> None:
    """Every ``VISIT_SWEEP_INTERVAL_S``: each runtime's timers (PR-09b starts it after startup)."""
    while True:
        await asyncio.sleep(VISIT_SWEEP_INTERVAL_S)
        _prune_recent(time.monotonic())
        for rt in list(_runtimes.values()):
            try:
                await rt.tick()
            except Exception as exc:  # noqa: BLE001 - A timing failure in one visit must not affect other visits.
                logger.warning("visit %s: tick failed: %r", rt.visit_id[:6], exc)


def _wire_upload_hooks() -> None:
    # Transcript recovery upload / report retries skip this process's in-flight visits (hook retained by transcript_upload).
    from main_routers.visit_router import transcript_upload

    transcript_upload.is_live = is_visit_live


def _take_livekit_codec() -> str:
    global _vp8_next_visit
    codec = "vp8" if _vp8_next_visit else "vp9"
    _vp8_next_visit = False
    return codec


def _prefer_vp8() -> None:
    global _vp8_next_visit
    _vp8_next_visit = True


def _remember_recent(rt: VisitRuntime) -> None:
    _prune_recent(rt.ended_at_mono)
    _recent[rt.visit_id] = rt


def _track(bucket: set, task: asyncio.Future) -> None:
    bucket.add(task)
    task.add_done_callback(bucket.discard)


def _memory_ports() -> _ports.SessionMemory:
    from main_logic.visit import local_chars, memory_commit, spool, subjects

    return _ports.SessionMemory(
        recall_subjects=subjects.resolve_visit_recall_subjects,
        pair_id=subjects.derive_pair_id,
        peer_char_id=subjects.derive_peer_char_id,
        roster=subjects.PeerRoster,
        spool=spool.VisitSpool,
        new_state=spool.new_state,
        handoff=memory_commit.last_summary_handoff,
        track_summary=memory_commit.track_last_summary,
        resolve_char_name=local_chars.resolve_char_name,
    )


def _new_room(*args, **kwargs):
    from main_logic.visit.room import VisitRoom

    return VisitRoom(*args, **kwargs)


def _side_rank() -> dict[str, int]:
    from main_logic.visit.memory_commit import SIDE_RANK

    return SIDE_RANK


def _short_code(uid: str) -> str:
    from main_logic.visit.subjects import derive_short_code

    return derive_short_code(uid)


async def _run_debrief(rt: VisitRuntime, *, input_stamp: float) -> None:
    from main_routers.visit_router.debrief import run_debrief

    await run_debrief(rt, input_stamp=input_stamp)


_ports.transport.install(_ports.SessionTransport(
    new_session=lambda rt: _Transport(rt),
    register=lambda session: register_transport_session(session),
    unregister=lambda session: unregister_transport_session(session),
    is_attached=lambda visit_id, side: transport_ws.is_transport_attached(visit_id, side),
    credentials_message=lambda *args, **kw: build_credentials_message(*args, **kw),
    new_grant=lambda *args, **kw: cr.VisitGrant(*args, **kw),
    new_liveness=lambda side, now: VisitLiveness(side, now),
    new_outbox=lambda *args, **kw: VisitOutbox(*args, **kw),
    new_sequencer=lambda **kw: InboxSequencer(**kw),
    new_limiter=lambda **kw: PeerRateLimiter(**kw),
    new_bucket=lambda *args, **kw: TokenBucket.full(*args, **kw),
    pause_peer_absent=PAUSE_PEER_ABSENT,
    pause_peer_away=PAUSE_PEER_AWAY,
    pause_self_reconnect=PAUSE_SELF_RECONNECT,
    take_codec=lambda: _take_livekit_codec(),
    prefer_vp8=lambda: _prefer_vp8(),
))
_ports.process.install(_ports.SessionProcess(
    defaults=lambda: runtime_deps(),
    make_inbox=lambda: _make_inbox(),
    cat_scene_enabled=lambda: VISIT_CAT_SCENE_ENABLED,
    register=lambda rt: _register(rt),
    unregister=lambda rt: _unregister(rt),
    remember_recent=lambda rt: _remember_recent(rt),
    is_live=lambda visit_id: is_visit_live(visit_id),
    account_epoch=lambda: account_epoch(),
    stop_generation=lambda: _stop_gen,
    stopped_since=lambda gen: _stopped_since(gen),
    spawn_background=lambda uid, factory: spawn_visit_background(uid, factory),
    detach=lambda coro: _detach(coro),
    keep_detached=lambda task: _keep_detached(task),
    retry_record=lambda *args, **kw: _retry_record_account(*args, **kw),
    track_credentials=lambda task: _track(_credential_requests, task),
    track_room_cancel=lambda task: _track(_room_cancels, task),
    track_write=lambda write: _track(_awaited_writes, write),
    track_cleanup=lambda task: _track(_outbox_cleanups, task),
    memory=lambda: _memory_ports(),
    new_room=lambda *args, **kw: _new_room(*args, **kw),
    new_journal=lambda root, visit_id: UploadJournal(root, visit_id),
    new_speech_router=lambda: SpeechRouter(),
    new_voice_state=lambda enabled: VoiceState(enabled=enabled),
    voice_default=lambda: VISIT_VOICE_DEFAULT,
    side_rank=lambda: _side_rank(),
    run_debrief=lambda *args, **kw: _run_debrief(*args, **kw),
))
_ports.names.install(_ports.SessionNames(
    short_code=lambda uid: _short_code(uid),
    prompt_lang=lambda: local_context.prompt_lang(),
    speaker_label=lambda speaker, lang: local_context.speaker_label(speaker, lang),
    protected_live=lambda *args: local_context.protected_live_display_names(*args),
    protected_display=lambda *args: local_context.protected_display_names(*args),
    sanitize_display=lambda *args, **kw: sanitize.sanitize_display_name(*args, **kw),
))
_ports.timeouts.install(_ports.SessionTimeouts(
    activation=lambda: VISIT_ACTIVATION_ALLOWANCE_S,
    interrupt=lambda: _INTERRUPT_MAIN_TURN_S,
    account_record=lambda: _ACCOUNT_RECORD_S,
    journal_open=lambda: _JOURNAL_OPEN_MAX_S,
    ended_after_display=lambda: _ENDED_AFTER_DISPLAY_S,
    close_wait=lambda: _CLOSE_WAIT_S,
    reserved_send=lambda: _RESERVED_SEND_MAX_S,
    shutdown_step=lambda: _SHUTDOWN_TASK_WAIT_S,
    display_flush=lambda: _DISPLAY_FLUSH_S,
    seal=lambda: _SEAL_MAX_S,
    session_close=lambda: _SESSION_CLOSE_S,
    shutdown=lambda: VISIT_SHUTDOWN_BUDGET_S,
    shutdown_room_cancel=lambda: _SHUTDOWN_ROOM_CANCEL_S,
    pump_idle=lambda: _PUMP_IDLE_S,
    handoff_poll=lambda: _HANDOFF_POLL_S,
    voice_off_send=lambda: _VOICE_OFF_SEND_S,
    voice_off_page=lambda: _VOICE_OFF_PAGE_S,
    renew_retry_base=lambda: _RENEW_RETRY_BASE_S,
    renew_retry_max=lambda: _RENEW_RETRY_MAX_S,
    voice_status_throttle=lambda: _VOICE_STATUS_THROTTLE_S,
    preflight=lambda: VISIT_CAPS_PREFLIGHT_TIMEOUT_S,
    sdk=lambda: VISIT_CAPS_SDK_TIMEOUT_S,
    ending_soon=lambda: VISIT_ENDING_SOON_S,
    idle=lambda: VISIT_IDLE_TIMEOUT_S,
    max_duration=lambda: VISIT_MAX_DURATION_S,
    reconnect=lambda: VISIT_SELF_RECONNECT_S,
    time_up_wrap_up=lambda: VISIT_TIME_UP_WRAP_UP_S,
    inbox_handoff=lambda: VISIT_INBOX_HANDOFF_ABS_MAX_S,
))
_wire_upload_hooks()


def register_visit_route_kind() -> None:
    """Register the ``neko_visit`` external route kind (import time; tests re-run it)."""
    from utils.external_route_registry import ExternalRouteKind, register_external_route_kind

    register_external_route_kind(ExternalRouteKind(
        kind=VISIT_ROUTE_KIND,
        is_active=is_visit_route_active,
        route_stream_message=route_stream_message,
        on_start_session=on_start_session,
        finalize_for_character=finalize_for_character,
        route_voice_transcript=route_voice_transcript,
        on_page_signal=on_page_signal,
        is_locked=is_visit_route_locked,
        has_background_tasks=has_visit_background_tasks,
        current_instance=current_instance,
    ))


__all__ = [
    "VisitRuntime", "VisitRefused", "RuntimeDeps", "start_visit", "end_visit", "stop_all",
    "visit_sweep_loop", "is_visit_live", "is_visit_route_active", "is_visit_route_locked",
    "has_visit_background_tasks", "spawn_visit_background", "register_visit_route_kind",
    "get_runtime", "get_runtime_by_visit", "recent_runtime", "live_runtimes", "on_page_signal",
    "hold_character_lifecycle", "hold_account_for_push", "end_visits_for_account_change", "account_change",
    "cancel_background_writes", "reset_pending_host_invites_for_desktop_restart",
    "active_host_visit_ids",
]
