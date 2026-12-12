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

"""``TaskAgentManager`` assembly and core lifecycle scheduling.

``__init__`` is the single home of every instance attribute (locks,
session tables, queues, caches, flags); the seven domain mixins
contribute methods only.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import sqlite3
import threading
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from nekopower.host import call_audit
from nekopower.host.capabilities import CapabilityRegistry
from nekopower.host.execution_audit import ExecutionAudit
from nekopower.host.ledger import (
    ACTIVE_STATUSES,
    ENDED_STATUSES,
    UNDER_WAY_STATUSES,
    Commission,
    Ledger,
    Session,
    Transition,
    extract_capability_target,
    is_external_taint_tool,
)
from nekopower.host.paths import DEFAULT_PROJECT, HostPaths
from nekopower.host.permissions import DENIED_BY_SETTINGS, PermissionDecision, PermissionGate, SessionActionScope
from nekopower.host.plugin_runs import PluginRunner
from nekopower.host.preferences import PreferenceStore
from nekopower.host.reports import CHANNEL_TASK_AGENT, Reporter
from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH, Runtimes
from nekopower.host.tree_work import PullRequestUnderReview, TreeWork
from nekopower import TASK_CONTROL_TOOLS
from .lifecycle import (
    ActiveSetFence,
    CleanupScope,
    RefCountFence,
    cleanup_commission_state,
)
from .types import (
    logger,
    _FORK_REMOVE_RETRIES,
    _SESSION_NOT_GIVEN_BACK,
    _REACHED,
    _THEN,
    _CAUGHT_UP_SECONDS,
    _SHUT_DOWN_REASON,
    _QUOTA_REASON,
    _QUOTA_RUN_REASON,
    _QUIET_FAILURES,
    _STOPPED_MEANWHILE_REASON,
    _WOKEN_REASON,
    _STOPPABLE_CHILD_STATUSES,
    _CHILD_DISABLED_TOOLS,
    _PRESET_ON_RECORD_WITHIN,
    _USAGE_REASON,
    _NO_PLACE_REASON,
    _STILL_WORKING,
    _CHANGING_TOOLS,
    _REPORT_TO_STATUS,
    SCREENSHOT_POOL,
    _STATUS_TO_REPORT,
    ModelConfigProvider,
    RuntimeFactory,
    UsageMeter,
    TokenUsageMeter,
    QuotaCheck,
    LessonSink,
    ForkRefused,
    LedgerLessonSink,
    _SessionAction,
    _WorkdirHold,
    _Beside,
    _LeaderAsk,
    _Session,
    _carried_on,
    _number,
    _ends_kept,
    _ended_as,
    _not_refused,
    _withdraw,
    _refused_answer,
    _refusal,
    _Handed,
    _Unsaid,
    _Found,
    _NonHumanNote,
    _shows_work_taken,
    _shows_run_at_work,
    default_runtime_factory,
    preset_notes,
    build_answers,
)
from .idle_compact import IdleCompactMixin
from .billing_usage import BillingUsageMixin
from .callbacks import CallbacksMixin
from .forks_beside import ForksBesideMixin
from .messaging import MessagingMixin
from .delegation import DelegationMixin
from .opening import OpeningMixin

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.task_agents`` via ``monkeypatch.setattr``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import task_agents as _task_agents_facade


class TaskAgentManager(
    IdleCompactMixin,
    BillingUsageMixin,
    CallbacksMixin,
    ForksBesideMixin,
    MessagingMixin,
    DelegationMixin,
    OpeningMixin,
    TreeWork,
):
    """Runs task agents for commissions. See the module docstring.

    What it does about the git worktrees members of a project work in,
    and about a leader's team, is in ``tree_work.py`` (``TreeWork``).
    """

    class _TaintedNote(_NonHumanNote):
        """A queued parent-bound child result carrying external-content taint until delivery."""

    def __init__(
        self,
        *,
        ledger: Ledger,
        preferences: PreferenceStore,
        permissions: PermissionGate,
        runner: PluginRunner,
        registry: CapabilityRegistry,
        reporter: Reporter,
        paths: HostPaths,
        model_config: ModelConfigProvider,
        gateway: Any = None,
        runtime_factory: RuntimeFactory = default_runtime_factory,
        enabled: Callable[[], bool] | None = None,
        max_concurrent: int | None = None,
        lessons: LessonSink | None = None,
        meter: UsageMeter | None = None,
        token_meter: TokenUsageMeter | None = None,
        quota_check: QuotaCheck | None = None,
        leases: Any = None,
        model_capabilities: Any = None,
        space: Any = None,
        dsh: Any = None,
        dsh_runtime_factory: Any = None,
        conversation: Any = None,
        switched_on: Callable[[], bool] | None = None,
        model_slots: Any = None,
        workbench: Any = None,
        on_doing: Callable[[str, str], None] | None = None,
        on_milestone: Callable[[str, str], None] | None = None,
    ) -> None:
        self._meter = meter
        self._token_meter = token_meter
        self._quota_check = quota_check
        self._on_doing = on_doing
        # Told the milestone a task agent reported while it goes on working
        # (``report`` with status ``progress``), for the HUD card of its
        # commission: the commission and the milestone, cut to size.
        self._on_milestone = on_milestone
        self._doing_last_sent_at: dict[str, float] = {}
        self._doing_last_text: dict[str, str] = {}
        self._doing_pending_timers: dict[str, asyncio.TimerHandle] = {}
        # ``nekopower.host.conversation.RecentConversation``, or None: then a
        # commission that opens a new session is handed no excerpt of what
        # was said in the main dialogue just before it.
        self._conversation = conversation
        # Whether NekoPower is switched on, as the task brain reads it; None
        # when nobody says. Asked before the host makes a model request of
        # its own (summing up an idle session), which no dispatch stands behind.
        self._switched_on = switched_on
        # ``nekopower.host.space.TaskAgentSpace``, or None: then task agents
        # start with nothing from earlier commissions and lessons stay in
        # the ledger.
        self._space = space
        # How many looks for the files a repository keeps for agents have
        # not come back yet (``_repository_documents``).
        self._document_scans = 0
        # ``nekopower.host.leases.BuiltinLeases``: who occupies the desktop and
        # the browser. A commission lets go of them when its run is over.
        self._leases = leases
        # ``nekopower.host.model_capabilities.ModelCapabilityStore``, or None:
        # then every model is taken to see pictures.
        self._model_capabilities = model_capabilities
        self._ledger = ledger
        self._preferences = preferences
        self._permissions = permissions
        self._execution_audit = ExecutionAudit(ledger)
        self._runner = runner
        self._registry = registry
        self._reporter = reporter
        self._paths = paths
        # The presets sessions are opened by: the built-in ones and the
        # user's template files (``templates.py``). Reads the disk; asked
        # in a thread.
        from nekopower.host.templates import TemplateStore

        self.templates = TemplateStore(paths.space)
        self._model_config = model_config
        self._platform_dialogue_models = None
        # Which model the sessions of each preset are sent to
        # (``role_models.py``). ``model_slots`` are the slots of the model
        # panel (``role_models.PluginModelSlots``); None where there are none
        # to read: then every session is sent to ``model_config``.
        from nekopower.host.role_models import RoleModels, RoleModelStore

        # One settling of a session's model at a time (``_session_model``):
        # the start of a queued commission and the settling as it was queued
        # do not each write a model of their own.
        # With how many hold or wait for it: it goes once none does.
        self._settle_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        # Commissions being settled before they are queued (``submit``),
        # which nothing that stops commissions finds anywhere else; and
        # those of them that were stopped meanwhile (``abort``).
        self._settling_for_queue: set[str] = set()
        self._stopped_while_settling: set[str] = set()
        self.role_models = RoleModels(
            store=RoleModelStore(paths.role_models_json),
            slots=model_slots,
            # Read through the manager each time: what it was given may be
            # replaced while the host runs.
            agent_config=lambda: self._model_config(),
            default_of=self.model_default_of,
        )
        self._gateway = gateway
        # The plugins a project writes in the plugin workbench (the group ``plugins``).
        from nekopower.host.plugin_dev import PluginDesk, Workbench

        self.plugin_desk = PluginDesk(
            workbench if workbench is not None else Workbench(),
            permissions=permissions,
            ledger=ledger,
            runner=runner,
            registry=registry,
            host_root=paths.root,
        )
        self._enabled = enabled
        self._max_concurrent = max_concurrent
        self._lessons: LessonSink = lessons or space or LedgerLessonSink(ledger)
        # The built-in runtime and, for a user who installed it, dsh
        # (``dsh`` is the host's ``nekopower.dsh.DshInstallation``, or None).
        # Each is created when a commission first runs in it.
        self._runtimes = Runtimes(
            on_event=self._on_runtime_event,
            callbacks=self._callbacks,
            builtin_factory=runtime_factory,
            dsh=dsh,
            **({"dsh_factory": dsh_runtime_factory} if dsh_runtime_factory is not None else {}),
        )
        # Told each command line that adds a plugin to dsh which the user said yes to, and where it runs.
        self._confirm_plugins: Callable[[str, str], None] | None = dsh.plugin_manager.approve if dsh is not None else None
        self._sessions: dict[str, _Session] = {}
        # Event callbacks and active pre-request budget states for 1:1 silent dialogue sessions driven by ``ChannelService``.
        self._dialogue_listeners: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._dialogue_active: set[str] = set()
        self._dialogue_budget: dict[str, dict[str, Any]] = {}
        self._closed_dialogue_sessions: dict[str, None] = {}
        self._delivered_dialogue_wakes: dict[int, str] = {}
        self._on_dialogue_compacted: Callable[[str], Awaitable[Any]] | None = None
        # Session-level matched/chosen stray topic slugs (0 LLM carry-over across follow-ups).
        self._session_topics: dict[str, str] = {}
        # Direct /runs may ask without starting a model runtime or taking a session slot.
        self._direct_questions: dict[str, _Session] = {}
        self._queue: deque[str] = deque()
        # The session each commission this manager has in hand is worked on
        # in (``ledger.Session.id``), from the moment it is handed over.
        self._session_of: dict[str, str] = {}
        # Which commission holds each session: the one at work in it, from
        # the moment it takes its place until it is over and its session has
        # left the runtime. A commission that waits for the user, or for
        # task agents it started, holds its session also while no runtime
        # has it open. This is how what a runtime says of a session is told
        # to be about a commission, and why the next commission of a session
        # waits for the one before it.
        self._held_by: dict[str, str] = {}
        self._unused_ask_copies: dict[str, Session] = {}
        # Text passed on to a commission that has not started yet.
        self._notes: dict[str, list[str]] = {}
        # What a start given up for the quota was to send, kept for the
        # next start; it comes before what that start is told, being older.
        self._carried: dict[str, list[str]] = {}
        # What a commission taken up again is told: an addition to a blocked or
        # failed one, or the answer to one whose waiting session was closed.
        self._resume: dict[str, str] = {}
        # Commissions whose task agent is being started again right now.
        self._taking_up: set[str] = set()
        # Commissions whose closed session an answer is taking up again right
        # now; a second answer to the same question is refused meanwhile.
        self._answering_closed: set[str] = set()
        # Ref-count backing for ``_answering_closed`` so an overlapping closed-answer
        # handoff from a freshly opened session neither drops its accepted answer nor
        # loses its fence when an earlier ``_answer_closed`` invocation unwinds.
        self._answering_closed_refs: dict[str, int] = {}
        # Being queued to be taken up again, while that status is written.
        self._requeueing: set[str] = set()
        # What is taking a commission up again, or queueing it, right now
        # for a sentence that may be called off (``still_wanted``): whether
        # it is still wanted, and the task that does it (``_called_off``).
        self._under_way: dict[str, tuple[Callable[[], bool], asyncio.Future[Any]]] = {}
        self._candidates: dict[str, tuple[str, ...]] = {}
        # What was ruled on a commission's web search before the call was
        # made (``_rule_on_host_tool``): the queries it was for, the refusal
        # or None, and until when it waits for the call (event loop time).
        self._search_rulings: dict[str, tuple[tuple[str, ...], PermissionDecision, float]] = {}
        # The same for what a leader in dsh is about to open (``_may_open``): what the user
        # was asked, what was decided, and until when it waits for the call.
        self._open_rulings: dict[str, tuple[dict[str, Any], PermissionDecision, float]] = {}
        # Commissions whose review is being written down right now
        # (``hold_session``); a start of one of them waits for that.
        self._held: dict[str, asyncio.Event] = {}
        # Sessions whose old files are being removed right now
        # (``hold_files``); a commission is started in one of them once that
        # is done.
        self._clearing: dict[str, asyncio.Event] = {}
        self._clearing_drops_transcript: set[str] = set()
        # Working directories currently being removed (``hold_workdir``), and
        # working directories already claimed by starting/running commissions
        # so directory cleanup and ``_start`` cannot overlap on the same path.
        self._clearing_workdirs: dict[str, _WorkdirHold] = {}
        self._clearing_workdirs_snapshot: tuple[_WorkdirHold, ...] = ()
        self._clearing_veto_lock = threading.Lock()
        self._starting_workdirs: dict[str, tuple[str, ...]] = {}
        # Commissions whose next start has its first model request counted
        # already: counted before they were woken, so that one whose quota
        # is used up is left to rest instead of failing on the way up.
        self._prepaid_starts: set[str] = set()
        # Sessions a start failed in, with how many did in a row and when (the
        # loop's time) a commission is next filed for the notes that wait for
        # it (``_start_failed``). Forgotten once the session takes a text.
        self._starts_failed: dict[str, tuple[int, float]] = {}
        # How often they were forgotten (a stop of everything): a start that was under way
        # when they last were is none that failed after it.
        self._starts_forgotten = 0
        # Wake requests to be made pending again that the ledger could not be
        # written for yet, and the task that tries again.
        self._unreturned: set[int] = set()
        self._returning: asyncio.Task[Any] | None = None
        # Likewise those to be put on record as taken: their session has
        # them, and the ledger could not be written when it said so.
        self._unconfirmed: set[int] = set()
        # Turns that ended while the ledger could not be written: the
        # commission, what it ended on and how it stood, the wake requests
        # whose notes that turn took, and what its session had taken that
        # the ledger did not have yet. Told when the ledger can be written
        # again (it tells each sender once, whoever asks), and of that
        # turn's notes only: one the session took since belongs to a later
        # turn.
        self._turns_owed: list[tuple[str, str, str, list[int], list[int]]] = []
        # Commissions that are over whose requests on their way could not be
        # looked up when they ended (``_return_untaken``), and when that
        # was: looked up again, for what they were handed by then.
        self._ended_unlooked: dict[str, float] = {}
        # The last count against the quota was refused. Cleared by the next
        # one that is not, which has what waits for the quota tried again.
        self._quota_out = False
        # While it is: when the quota is next asked on behalf of something
        # that waits to be woken (ledger clock).
        self._quota_asked_again_at = 0.0
        # Monotonic counter incremented on every shared free-quota denial so
        # stale async quota probes resolving ``True`` cannot clear a newer refusal.
        self._quota_deny_epoch = 0
        # ``nekopower.host.wakes.SessionWakes``, or None: told when there is
        # something new to hand over, or when what was held may go now.
        self._waker: Any = None
        # ``nekopower.host.cron.CronScheduler``, or None: backs the on-demand ``cron`` tool.
        self._cron: Any = None
        self._cron_rulings: dict[str, tuple[dict[str, Any], PermissionDecision, float]] = {}
        # Cross-session Messenger hooks injected by ``NekoPowerHost`` for ``ask_session("main")``,
        # ``dialogue`` note delivery, and dynamic ``dialogue_ask_max_requests`` / ``side_answer_max_per_hour``.
        self._memory_bridge: Any = None
        self._governance: Any = None
        # The places with temporary ``limit_bonuses`` counted in, as last read
        # (``_read_limit``); None until read, or when governance cannot be read.
        self._governed_most: int | None = None
        self._deliver_dialogue_note: Any = None
        self._ask_dialogue_fork_max_requests: dict[str, int] = {}
        # What she and the user said just before a commission was handed
        # over (``conversation.Turn``), kept from then until its session is
        # opened: a commission may wait for its place, and what is said
        # meanwhile is not what it refers to.
        self._excerpts: dict[str, list[Any]] = {}
        # Commissions dispatched from a voice/ASR turn so their opening prompt
        # can include a short speech-recognition tolerance note without altering
        # the HUD instruction or plugin user_text.
        self._voice_dispatched: set[str] = set()
        # Small-model split verdict and verbatim turn utterance for commissions
        # dispatched via ``also_new`` alongside a permission reply.
        self._also_new_context: dict[str, Any] = {}
        # Sessions whose record a runtime is making from another's right
        # now (``fork_session``), each with what waits for the runtime's word.
        self._forks: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # The commissions no task agent started whose work has used as much
        # as it may and for which the user allowed no more: every task agent
        # of such a one is told to hand over what it has. And, for each such
        # commission, the lock that keeps the user from being asked the same
        # thing by two of its task agents at once.
        self._refused_more: set[str] = set()
        self._usage_asks: dict[str, asyncio.Lock] = {}
        # Sessions the host has open by itself, for no commission (summing
        # up an idle one): what the runtime says of such a session goes to
        # whoever opened it, here, and to no commission.
        self._service: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        # Free-key classification for active service sessions:
        # session_id -> (free_primary, free_fallback, usage_key).
        self._service_free: dict[str, tuple[bool, bool, str]] = {}
        # TokenTracker metadata for active service sessions:
        # session_id -> (primary_model, fallback_model, call_type).
        self._service_tracker_meta: dict[str, tuple[str, str, str]] = {}
        # Prepaid summary request allowance paid by _charge() for active free service sessions.
        self._service_prepaid: dict[str, int] = {}
        # Idle sessions that are to be summed up, each with the timer that
        # says when; those being summed up right now, each with its task.
        self._idle_timers: dict[str, asyncio.TimerHandle] = {}
        self._idle_schedule_seq = 0
        self._idle_schedule_gen: dict[str, int] = {}
        self._compacting: dict[str, asyncio.Task[Any]] = {}
        # How many times in a row the host asked a session to sum itself up
        # and got no whole summary (``TASK_AGENT_IDLE_COMPACT_MAX_FAILURES``).
        # In memory only: a host that is started again counts from none.
        self._idle_compact_failures: dict[str, int] = {}
        # Sessions that are being given back after a summing up, each with
        # the task that does it.
        self._idle_over: dict[str, asyncio.Task[Any]] = {}
        # How often everything was stopped, and the sessions that were in
        # use when it last was: nothing is asked of a model for them by
        # the host itself until something new is to be worked on in them.
        self._idle_stops = 0
        self._idle_stopped: set[str] = set()
        # Wall-clock timestamp and model_key of the last non-summary request per
        # Last (request_start_wall, request_end_wall, model_key) per session for
        # bidirectional prompt-cache TTL learning (Decision 1 Option A).
        self._last_cache_request_at: dict[str, tuple[float, float, str]] = {}
        # Pending ask_ephemeral side-question futures keyed by ask_id.
        self._ephemeral_waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # Free-primary ephemeral ask_ids already metered by ask_ephemeral().
        self._prepaid_ephemeral_asks: set[str] = set()
        # Idle timers unloading long-unanswered waiting_user runtime sessions.
        self._wait_unload_timers: dict[str, asyncio.TimerHandle] = {}
        # Subagents currently winding up under interrupt_agent(graceful=True):
        # commission_id -> (remaining_wrap_up_requests, steered_notice_input_num).
        self._graceful_wind_up: dict[str, tuple[int, int]] = {}
        # Sessions whose idle service teardown observed a staged sidecar event.
        self._service_staged: set[str] = set()
        # Sessions a copy is being made from right now, each with how many:
        # what was said in them is not removed until the copy is on record
        # (``hold_files``), or it would be made of a record that is going,
        # and kept when the session it came from starts over.
        self._copying_from: dict[str, int] = {}
        # Held from when the names of a team are read for the name of a task
        # agent its lead starts, or of a question it asks, until that one is
        # filed (``_cb_subagent_start``, ``_cb_session_ask``): two started
        # at once are not given the same name.
        self._naming_members = asyncio.Lock()
        # Copies whose making was given up (the runtime took too long,
        # whoever asked for it left, the host shuts down), each with the
        # directory it was to be written into.
        self._forks_given_up: dict[str, str] = {}
        # Copies the runtime was asked for that are still waited for,
        # each with the directory it is written into.
        self._fork_dirs: dict[str, str] = {}
        # Copies the runtime has written that are being put on record.
        # Not among the tasks shutting down gives up on: each is carried
        # through, to a copy that is on record or to one that is removed.
        self._fork_records: set[asyncio.Task[Any]] = set()
        # Session IDs whose fork files have been written by the runtime and are
        # awaiting ledger registration in ``_put_fork_on_record``.
        self._registering_forks: set[str] = set()
        # Normalized directory paths of active ``side_ask`` read-only forks.
        self._side_ask_dirs: set[str] = set()
        # Serializes background orphan directory reconciliation sweeps.
        self._orphan_dirs_lock = asyncio.Lock()
        # What requests used that the ledger did not take when it was to be
        # written, by session and commission (requests, input, output,
        # cache reads, cache writes, and how long the conversation was as
        # of the last of them that said so): written with the next one,
        # when the session is let go of, or when the host shuts down.
        # The last two: that length, and when it was said (``_context_said``).
        self._usage_owed: dict[tuple[str, str | None], tuple[int, int, int, int, int, int | None, int]] = {}
        # Writes of usage under way. Not among the tasks shutting down
        # gives up on: what such a write comes to (written, or owed) is
        # for it alone to tell.
        self._usage_writes: set[asyncio.Task[Any]] = set()
        # Number of in-flight usage writes per session for safe idle-table pruning.
        self._usage_writes_for: dict[str, int] = {}
        # How many are reading the account of a commission right now: no
        # write of usage begins meanwhile (``_usage_read``), and which
        # were put off for it. And where what is put off is noted apart
        # (``_UsageCut``).
        self._usage_reading = 0
        self._usage_put_off: set[tuple[str, str | None]] = set()
        self._usage_late: list[dict[Any, Any]] = []
        # Commissions whose task agent was told to hand over what it has,
        # each with the requests it has left for that: kept apart from
        # the session it was told in, which an idle runtime closes while
        # the task agent waits for an answer. The session that is opened
        # for the answer goes on with these, and is told again.
        self._winding_up: dict[str, int] = {}
        # A count that goes up with every request that says how long its
        # session's conversation is, and for each session the count of
        # the one the ledger has: what an older request said of it,
        # written late, does not take the place of what a newer one did.
        self._context_said = 0
        self._context_written: dict[str, int] = {}
        # One write of a session's usage at a time: whether a length is
        # the newest is looked at, the ledger written and the count
        # noted with nothing of the same session in between.
        self._usage_locks: dict[str, asyncio.Lock] = {}
        # Waiter reference counts for ``_usage_locks`` so idle locks are never
        # dropped while another coroutine holds a reference to them.
        self._usage_lock_refs: dict[str, int] = {}
        # When each session last made a model request (the loop's clock):
        # whether a provider most likely still has the head of its requests
        # in its cache, for a copy of it (``_carry_on_in_copy``).
        self._last_request_at: dict[str, float] = {}
        # Sessions a copy is being made of right now for commissions that
        # are to be carried on in it, each with those commissions.
        self._copying_for: dict[str, set[str]] = {}
        # For a commission whose opening message tells its session what
        # copies of it finished: those commissions (``_copies_said``).
        self._forks_said: dict[str, list[str]] = {}
        # By commission: the merges its opening message tells its session of (rows of
        # ``agent_events``), on record as told once that message was taken.
        self._merged_said: dict[str, list[int]] = {}
        # The same as they were read for a commission's opening, whether or not it says them.
        self._merged_ids: dict[str, list[int]] = {}
        # What the message that opens a commission in a leader's session
        # tells of the commissions the leader handed over, by the commission
        # it opens: on record as told once the session took the message
        # (``_note_opened``), under a name of its own (``told_to_leader``).
        self._handed_said: dict[str, list[tuple[str, int]]] = {}
        # What tells whether a commission is a side question
        # (``LexicalDecisionModel.side_question``), and, for a commission it
        # was asked of, what it was asked about and what it said: asked once
        # for the same words (``_is_side_question``).
        self._side_question_judge: Callable[[str, str, str], Awaitable[bool | None]] | None = None
        # What tells whether work told apart from what a busy member is at goes on with it
        # all the same (``set_beside_judge``).
        self._beside_judge: Callable[[str, str, str, list[str]], Awaitable[bool | None]] | None = None
        # Where her commissions go, and the members and leaders of projects.
        from nekopower.host.families import Families

        self.families = Families(ledger, space, paths, clock=ledger._clock, changes_files=self._opened_to_change_files)
        # By session: the project it writes files in, in the project's own
        # directory, and the member it does so for. One such member works
        # in a project at a time (``_session_free_for``); one that works in
        # a git worktree of its own is not among them.
        self._writes_in: dict[str, tuple[str, str]] = {}
        # The git worktrees members work in, and a leader's team (``tree_work.py``).
        self._init_tree_work()
        # (One manager of worktrees for the host: its locks are its own.)
        self.families._worktrees = self.worktrees
        # What the user said to a commission while its leader was handing
        # it over, by commission: from the leader's call until the
        # commission is queued for the task agent it goes to, which is
        # told it then, in the user's words (``_handed_over``). Kept
        # apart from the leader's session, which is let go of in between.
        self._said_while_handed: dict[str, list[str]] = {}
        # The projects whose task agents are being noted as ones that change
        # files or not, several together (task agents that just became its
        # members, and those they started): until all are, none that
        # changes files starts in it, whatever else comes free meanwhile.
        # Counted: two lots may be noted in one project at a time, and it is
        # held until the last of them is through.
        self._noting: dict[str, int] = {}
        # The commissions a ``hand_over`` call is at work on: a second call
        # for one, made beside it, is refused before either awaits anything.
        self._handing_claims: set[str] = set()
        self._side_said: dict[str, tuple[str, tuple[str, ...], bool]] = {}
        # Project sessions that copies of them have news for (a commission
        # they finished, or handed back), to be told while at work
        # (``_tell_of_copies``); those being told this moment; and, for
        # each, the commissions handed back to it that it was not told of.
        self._copy_news: set[str] = set()
        self._telling_of_copies: set[str] = set()
        # Those finished commissions that a text on its way to their
        # session tells of: not told again meanwhile.
        self._copies_on_the_way: set[str] = set()
        self._handed_back_news: dict[str, list[tuple[str, str]]] = {}
        # Sessions a commission a copy handed back is being queued for this
        # moment, or that a commission is being put on record with a copy
        # of, each with how many: nothing else starts in them meanwhile.
        self._handing_back_to: dict[str, int] = {}
        # Commissions of hers that went to the member that works in a project without a
        # leader for being that member's project's, and say something plainly apart from
        # what it works on (``Verdict.apart``), each with that member: from where it is
        # queued (``submit``) to where it is looked at, once (``_try_beside``).
        self._apart: dict[str, str] = {}
        # The queued commissions the user is asked about, or that another member is being
        # made for: whether another member is to do them beside the busy one they wait
        # for (``_beside``). They keep their places in the queue meanwhile.
        self._asking_beside: dict[str, _Beside] = {}
        # What the user said of a leader for the project of a commission that was asked about
        # before it was placed, with what the rule that was met returned
        # (``families.LeaderWanted``): from the answer to where it is placed again (``_give_session``).
        self._leader_rulings: dict[str, tuple[bool, Any]] = {}
        # The sessions of members that are being merged into others this moment (``merge``):
        # nothing that waits for one of them starts there until it is the other's.
        self._merging: set[str] = set()
        # What the user said of a change to who works on a project that a task agent in dsh is
        # about to propose, asked ahead of the call (``_may_staff``): what was asked, what was
        # decided, and until when the call that follows is answered by it.
        self._staff_rulings: dict[str, tuple[dict[str, Any], PermissionDecision, float]] = {}
        # How many changes to who works on a project the user is being asked about this moment,
        # by character and project: counted with those of the day that are on record.
        self._staff_asking: dict[tuple[str, str], int] = {}
        # The same of one commission, by what is proposed: the same kind is put once for it.
        self._staff_proposing: set[tuple[str, str]] = set()
        # Held while those two and what is on record are looked at, and while one that was
        # answered is put on record and taken out of them: counted as one or the other, always.
        self._staff_counting = asyncio.Lock()
        # By commission: whose project the user is being asked about a leader for (character, project).
        self._leader_asks: dict[str, tuple[str, str]] = {}
        self._starting: set[asyncio.Task[Any]] = set()
        # Merges that are being carried out (``merge``): gone through to the end before the
        # ledger is closed, and never cancelled (the record and what waits here are one).
        self._merges: set[asyncio.Future[Any]] = set()
        # By commission: the session it is being handed over to, from the moment its leader's
        # session is let go of until it is the other's on record (``_handed_over``).
        self._handing_to: dict[str, str] = {}
        # Members made for a commission that is handed over, while each is made ready for it.
        self._made_for_hand_over: set[str] = set()
        self._control_settlements: set[asyncio.Task[None]] = set()
        self._read_corrections: dict[str, tuple[call_audit.Call, str, str | None]] = {}
        # Commissions and sessions that ingested external untrusted input (for space taint checks).
        self._tainted_commissions: set[str] = set()
        self._tainted_sessions: set[str] = set()
        # Per-session clear generation counter so stale taint retries from a
        # pre-clear history never overwrite a freshly cleared session.
        self._session_taint_seq = 0
        self._session_taint_gen: dict[str, int] = {}
        # Number of in-flight ``_persist_session_taint`` tasks per session.
        self._taint_persisting: dict[str, int] = {}
        # Session IDs mapped to the clear generation whose space_tainted=1 write
        # failed and should be retried on the next boundary.
        self._unpersisted_tainted_sessions: dict[str, int] = {}
        # Staged answer taint per commission indexed by sent input number; committed on ``taken``, dropped on refusal.
        self._pending_input_taint: dict[str, dict[int, str]] = {}
        # In-flight external tool calls per commission (taint is applied on non-error tool_end).
        self._pending_external_calls: dict[str, dict[str, tuple[str, str]]] = {}
        # Active working directory per commission for resolving relative read paths.
        self._session_workdirs: dict[str, str] = {}
        # Space overflow entry keys already prefetched per session to avoid cross-commission repeats.
        self._prefetched_by_session: dict[str, set[str]] = {}
        # Overflow entry map from each session's active system prompt snapshot (used on snapshot reuse).
        self._snapshot_overflow_by_session: dict[str, dict[str, set[str]]] = {}
        # Space brief fingerprints and prefetched keys awaiting runtime acceptance of their prompt.
        self._pending_space_fp: dict[str, tuple[int, dict[str, Any]]] = {}
        self._pending_prefetched: dict[str, tuple[int, list[str]]] = {}
        # Staged post-compaction space marks & recovered lazy groups awaiting ack_token.
        self._pending_compaction_fp: dict[str, tuple[str, str, dict[str, Any] | None, tuple[str, ...]]] = {}
        # In-flight read tool calls and authorized space entry paths awaiting successful tool_end.
        self._pending_space_reads: dict[str, dict[str, str]] = {}
        self._authorized_space_reads: dict[str, list[Any]] = {}
        self._space_read_tasks: set[asyncio.Task[Any]] = set()
        # Optional liveness and readiness predicates retained for queued commissions (e.g. cron jobs).
        self._queued_wanted: dict[str, Callable[[], bool]] = {}
        self._queued_ready: dict[str, Callable[[], bool]] = {}
        self._deferred_queued: set[str] = set()
        self._on_deferred_queue: Callable[[], None] | None = None
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None
        self._closed = False
        permissions.set_asker(self.ask_permission)
        # A task agent started by another is covered by what the user allowed
        # for that one's session.
        permissions.set_parent_lookup(self._ledger.permission_parent)
        # A commission that holds a session without having it open (it waits
        # for an answer) can end without a word from a runtime: stopped, say.
        self._unsubscribe = ledger.subscribe(self._on_commission_change)

    # -- state ------------------------------------------------------------

    @property
    def limit(self) -> int:
        if self._max_concurrent is not None:
            return self._max_concurrent
        if self._governed_most is not None:
            return self._governed_most
        from config.nekopower_settings import TASK_AGENT_MAX_CONCURRENT

        return TASK_AGENT_MAX_CONCURRENT

    async def _read_limit(self, *, give_out: bool = True) -> None:
        """Read the places anew, temporary ``limit_bonuses`` counted in.

        Read wherever a commission is given a place (``submit``,
        ``_start_next``, ``_take_up_again``, ``_carry_on_in_copy``,
        ``_beside``), before the looks there that nothing awaited may come
        between: ``limit`` stays what was read last for the looks that cannot
        wait. A bonus that runs out is seen at the next of these; what is at
        work then goes on, and nothing more starts until fewer are. One that
        runs out while it is being read (after the ledger looked, before this
        has what it found) is seen at the read after: until then a place may
        still be given by it, never more than default and ``max_bonus``
        together, which stay below ``DSH_SESSION_SLOTS``. Without
        governance, or when it cannot be read, the default holds. With
        ``give_out``, places more than before go to those queued as well.
        """
        if self._max_concurrent is not None:
            # Set by whoever made the manager: no raise counts.
            return
        before = self.limit
        governance = self._governance
        most: int | None = None
        if governance is not None and callable(getattr(governance, "effective_limit", None)):
            try:
                most = max(1, int(await governance.effective_limit("task_agent_max_concurrent", scope_key="global")))
            except Exception:  # noqa: BLE001 - fall back to the default
                if self._governed_most is not None:
                    # Read before: a raise granted then counts no more from here on.
                    logger.warning("reading the places of task agents failed; back to the default", exc_info=True)
                else:
                    logger.debug("reading the places of task agents failed; using the default", exc_info=True)
        self._governed_most = most
        if give_out and self.limit > before and self._queue and not self._closed:
            self._spawn(self._start_next())

    async def on_budget_changed(self) -> None:
        """Refresh the governed concurrency limit immediately after a governance budget change.

        Invoked directly by ``GovernanceStore``'s ``on_budget_changed`` hook
        with no timer or polling loop: when a temporary concurrency bonus raises
        ``task_agent_max_concurrent``, queued commissions start right away.
        """
        if self._closed:
            return
        await self._read_limit(give_out=True)

    def _live_session_dir_snapshot(self) -> tuple[set[str], set[str]]:
        """Return ``(live_ids, live_dirs)`` currently referenced by in-memory manager state."""
        live_ids: set[str] = set()
        live_dirs: set[str] = set()
        live_ids.update(self._forks)
        live_ids.update(self._fork_dirs)
        live_ids.update(self._registering_forks)
        live_ids.update(self._forks_given_up)
        live_ids.update(self._held_by)
        live_ids.update(self._clearing)
        live_ids.update(self._held)
        live_ids.update(self._copying_from)
        live_ids.update(self._compacting)
        live_ids.update(self._idle_over)
        for live in self._sessions.values():
            if live.session_id:
                live_ids.add(live.session_id)
        for sid in self._session_of.values():
            if sid:
                live_ids.add(sid)
        for raw in (*self._fork_dirs.values(), *self._forks_given_up.values()):
            if raw:
                live_dirs.add(os.path.normcase(os.path.normpath(str(raw))))
        live_dirs.update(self._side_ask_dirs)
        return live_ids, live_dirs

    async def reconcile_orphan_dirs(self) -> dict[str, list[str]]:
        """Sweep stale ``side_ask`` temp dirs and unrecorded fork/session directories.

        Runs lazily on first host use (never at startup). Protects every
        session/commission recorded in the ledger, every in-flight fork or
        ``side_ask`` directory tracked in memory, symlinks/reparse points, and
        any unrecorded session directory that contains a non-empty ``work/``
        directory.
        """
        import shutil
        import stat
        from pathlib import Path

        def _is_reparse_or_link(path: Path) -> bool:
            try:
                if path.is_symlink():
                    return True
                st = os.lstat(path)
                reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                if reparse_flag and (getattr(st, "st_file_attributes", 0) & reparse_flag):
                    return True
                return not stat.S_ISDIR(st.st_mode)
            except OSError:
                return True

        def _has_nonempty_work_dir(path: Path) -> bool:
            work = path / "work"
            if not os.path.lexists(str(work)):
                return False
            if _is_reparse_or_link(work):
                return True
            try:
                with os.scandir(work) as it:
                    return next(it, None) is not None
            except OSError:
                return True

        def _scan_candidates() -> tuple[list[Path], list[Path]]:
            side_ask_candidates: list[Path] = []
            fork_candidates: list[Path] = []
            side_root = self._paths.side_ask_temp_dir()
            if side_root.is_dir() and not _is_reparse_or_link(side_root):
                try:
                    with os.scandir(side_root) as entries:
                        for entry in entries:
                            if not entry.name.startswith("neko-sideask-"):
                                continue
                            cand = side_root / entry.name
                            if not _is_reparse_or_link(cand):
                                side_ask_candidates.append(cand)
                except OSError:
                    logger.warning("scanning side-ask temp directory %s failed", side_root, exc_info=True)
            projects_root = self._paths.projects_sessions_root()
            if projects_root.is_dir() and not _is_reparse_or_link(projects_root):
                try:
                    with os.scandir(projects_root) as proj_entries:
                        proj_dirs = [projects_root / e.name for e in proj_entries if not _is_reparse_or_link(projects_root / e.name)]
                except OSError:
                    logger.warning("scanning projects directory %s failed", projects_root, exc_info=True)
                    proj_dirs = []
                for proj_dir in proj_dirs:
                    sessions_dir = proj_dir / "sessions"
                    if not sessions_dir.is_dir() or _is_reparse_or_link(sessions_dir):
                        continue
                    try:
                        with os.scandir(sessions_dir) as sess_entries:
                            for entry in sess_entries:
                                cand = sessions_dir / entry.name
                                if not _is_reparse_or_link(cand):
                                    fork_candidates.append(cand)
                    except OSError:
                        logger.warning("scanning sessions directory %s failed", sessions_dir, exc_info=True)
            return side_ask_candidates, fork_candidates

        def _remove_dir(path: Path) -> bool:
            if not os.path.lexists(str(path)) or _is_reparse_or_link(path):
                return False
            shutil.rmtree(path, ignore_errors=True)
            return not os.path.lexists(str(path))

        async with self._orphan_dirs_lock:
            result: dict[str, list[str]] = {"side_ask_removed": [], "fork_removed": []}
            if self._closed:
                return result
            live_ids_before, live_dirs_before = self._live_session_dir_snapshot()
            side_ask_candidates, fork_candidates = await asyncio.to_thread(_scan_candidates)
            if self._closed or (not side_ask_candidates and not fork_candidates):
                return result
            # Snapshot live registrations AFTER the disk scan and BEFORE querying
            # the ledger so a fork or side-ask created during `_scan_candidates`
            # that finishes registering while `known_session_dir_refs` runs cannot
            # slip between `live_ids_before`, `known_ids`, and `live_ids_after`.
            live_ids_mid, live_dirs_mid = self._live_session_dir_snapshot()
            known_ids, known_dirs = await self._ledger.known_session_dir_refs()
            if self._closed:
                return result
            live_ids_after, live_dirs_after = self._live_session_dir_snapshot()
            protected_ids = known_ids | live_ids_before | live_ids_mid | live_ids_after
            protected_dirs = known_dirs | live_dirs_before | live_dirs_mid | live_dirs_after

            for cand in side_ask_candidates:
                if self._closed:
                    break
                norm = os.path.normcase(os.path.normpath(str(cand)))
                if norm in protected_dirs:
                    continue
                if await asyncio.to_thread(_remove_dir, cand):
                    result["side_ask_removed"].append(str(cand))

            for cand in fork_candidates:
                if self._closed:
                    break
                norm = os.path.normcase(os.path.normpath(str(cand)))
                if cand.name in protected_ids or norm in protected_dirs:
                    continue
                if await asyncio.to_thread(_has_nonempty_work_dir, cand):
                    continue
                if await asyncio.to_thread(_remove_dir, cand):
                    result["fork_removed"].append(str(cand))

            return result

    @property
    def running(self) -> list[str]:
        """Return the commissions that hold a session right now."""
        return list(self._sessions)

    @property
    def queued(self) -> list[str]:
        return list(self._queue)

    @property
    def runtime_started(self) -> bool:
        return self._runtimes.started

    @property
    def _runtime(self) -> Any:
        """The built-in runtime, if it was created."""
        return self._runtimes.get(RUNTIME_BUILTIN)

    def _runtime_of(self, session: _Session) -> Any:
        """Return the runtime a session is in, or None.

        A session that was not started anywhere yet is spoken of to the
        built-in runtime, as far as that was created: it answers that it
        does not know the session, which is what the caller acts on.
        """
        return session.runtime if session.runtime is not None else self._runtimes.get(RUNTIME_BUILTIN)

    @property
    def dsh_error(self) -> str | None:
        """Why dsh could not be used the last time a commission was to run in it, if it could not."""
        return self._runtimes.dsh_error

    def sessions_in(self, runtime_name: str) -> list[str]:
        """Return the commissions whose sessions are in a runtime right now."""
        return [session.commission_id for session in self._sessions.values() if session.runtime_name == runtime_name]

    @property
    def dsh_runtime(self) -> Any:
        """The dsh runtime, if it was created and not ended since."""
        return self._runtimes.get(RUNTIME_DSH)

    async def stop_dsh(self, then: Any = None, *, clear: Any = None) -> bool:
        """End the dsh runtime and its process, unless a session is in it. Returns whether it is stopped.

        For removing dsh or installing it anew: its program cannot be
        replaced while it runs. ``then`` (a coroutine function) does that,
        and no commission starts dsh until it is done. With ``clear`` (one as
        well, which stops what is at work in dsh) it is ended whoever is in
        it: their sessions are closed, and go on when they are taken up again.
        """
        return await self._runtimes.retire_dsh(lambda: bool(self.sessions_in(RUNTIME_DSH)), then, clear=clear)

    async def available(self, session: Session | None = None) -> tuple[bool, str]:
        """Return whether a task agent could be started, and if not, why.

        In ``session`` when one is given: by the model it is sent to
        (``session_model``, which is looked at, not settled). Otherwise in
        a new session of a commission she hands over, one of no project
        (preset ``general``) or the lead of a project (``boss``), or in a
        session there is that she may go on with: one settled on a slot
        that has a model.
        """
        off = self._switched_off()
        if off:
            return False, off
        try:
            if session is not None:
                config = (await self.session_model(session, record=False)).config
            else:
                config = None
                for candidate in (
                    self._new_session_model, lambda: self._new_session_model("boss"), self._settled_model
                ):
                    # One that cannot be read does not keep the others from being asked.
                    try:
                        found = await candidate()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the next one is asked
                        logger.warning("a model task agents could go to cannot be read: %s", type(exc).__name__)
                        continue
                    if found is not None and found.config and found.config.get("model"):
                        config = found.config
                        break
        except Exception as exc:  # noqa: BLE001 - no usable configuration
            logger.warning("the task agent model configuration cannot be read: %s", type(exc).__name__)
            return False, "not_enabled"
        if not config or not config.get("model"):
            return False, "not_enabled"
        return True, ""

    def _switched_off(self) -> str:
        """Say why no task agent may be started whatever its model (``available``); "" when one may."""
        if self._closed:
            return "disabled"
        if self._enabled is not None:
            try:
                if not self._enabled():
                    return "not_enabled"
            except Exception:  # noqa: BLE001 - an unreadable switch counts as off
                return "not_enabled"
        return ""

    async def _settled_model(self) -> Any:
        """Return the model a session settled on a slot would be opened with now; None when there is none.

        By the rule such a session is opened by (``RoleModels.again``): a
        slot pointed elsewhere since does not count.
        """
        from nekopower.host.role_models import SlotUnavailable

        for slot, ident, tier in await self._ledger.settled_slots():
            try:
                choice = await self.role_models.again(slot, ident, tier)
            except SlotUnavailable:
                continue
            if choice.config and choice.config.get("model"):
                return choice
        return None

    async def _new_session_model(self, preset: str = "general") -> Any:
        """Return the model a new session of hers that no session started would be sent to (preset ``general`` unless named)."""

        async def nobody() -> Any:
            return None

        return await self.role_models.choose(preset, None, nobody)

    # -- runtime ----------------------------------------------------------

    def _callbacks(self) -> Any:
        from nekopower.runtime import HostCallbacks

        return HostCallbacks(
            decide_permission=self._cb_permission,
            execution_action=self._cb_execution_action,
            native_execution_action=self._cb_native_execution_action,
            task_control_begin=self._begin_task_control,
            ask_user=self._cb_ask_user,
            report=self._cb_report,
            note_lesson=self._session_action("note_lesson", self._cb_note_lesson),
            web_search=self._cb_web_search,
            subagent_start=self._cb_subagent_start,
            subagent_list=self._cb_subagent_list,
            subagent_send=self._cb_subagent_send,
            subagent_interrupt=self._cb_subagent_interrupt,
            session_list=self._session_action("list_sessions", self._cb_session_list),
            session_read=self._session_action("read_session", self._cb_session_read),
            session_send=self._session_action("message_session", self._cb_session_send),
            wake_schedule=self._session_action("schedule_wake", self._cb_wake_schedule),
            session_ask=self._session_action("ask_session", self._cb_session_ask),
            session_cron=self._session_action("cron", self._cb_session_cron),
            hand_over=self._cb_hand_over,
            staff=self._cb_staff,
            plugins=self._cb_plugins,
            start_team=self._cb_start_team,
            budget=self._cb_budget,
            refresh_space_brief=self._cb_refresh_space_brief,
            plan_approval=self._cb_plan_approval,
            goal_evaluate=self._cb_goal_evaluate,
        )

    async def _begin_task_control(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Admit a native local-state operation. Its terminal runtime event settles the same row."""
        commission_id = self._at_work_in(session_id)
        session = self._sessions.get(commission_id)
        name, key = payload.get("tool"), payload.get("call_id")
        if session is None or not isinstance(name, str) or name not in TASK_CONTROL_TOOLS or not isinstance(key, str) or not key:
            return {"allow": False}
        live = self._permissions.current_run(commission_id)
        try:
            record = await call_audit.start_call(self._ledger, commission_id, "task_control", name)
        except (call_audit.AuditFull, call_audit.CommissionEnded) as exc:
            return {"allow": False, "reason": str(exc)}
        scope = SessionActionScope("runtime:task-control", name, commission_id)
        grant = None
        admitted = False
        outcome = "denied"
        try:
            decision = await self._permissions.check(commission_id, "session_action", scope=scope, hold_once=True)
            grant = decision.grant_id
            record.grant_id = self._permissions.authorization_ref(grant)
            if (
                payload.get("refused") or not grant or not self._permissions.grant_active(grant)
                or not live() or self._sessions.get(commission_id) is not session or session.closing
                or self._at_work_in(session_id) != commission_id or key in session.control_calls
            ):
                return {"allow": False}
            session.control_calls[key] = (record, grant)
            admitted = True
            return {"allow": True}
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            if not admitted:
                self._permissions.release_grant(grant)
                await call_audit.finish_call(record, outcome)

    def _session_action(self, tool: str, callback):
        """Capture the caller before SQLite yields. A note does not carry this receipt."""
        async def invoke(session_id: str, payload: dict[str, Any]):
            commission_id = self._at_work_in(session_id)
            live = self._permissions.current_run(commission_id)

            async def perform(action: _SessionAction):
                if self._at_work_in(session_id) != commission_id:
                    action.record.status = "denied"
                    raise RuntimeError("the originating run has ended")
                return await callback(session_id, payload, action)

            if tool != "ask_session":
                return await self._perform_action(commission_id, tool, perform, live)
            # Once filing has started, the handoff owns both the loan and the audit.
            # Losing the ACP waiter must neither cancel it nor keep the waiter blocked.
            handing_over = asyncio.Event()
            work = self._spawn(self._perform_action(commission_id, tool, perform, live, handing_over))
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                if not handing_over.is_set():
                    work.cancel()
                work.add_done_callback(lambda done: None if done.cancelled() else done.exception())
                raise

        return invoke

    async def _correct_undelivered_read(self, record: call_audit.Call, status: str, reason: str | None = None) -> None:
        # A cancelled caller must still observe cancellation if SQLite is temporarily
        # unavailable. Keep only the receipt and the intended terminal status.
        correction = self._read_corrections.setdefault(record.call_id, (record, status, reason))
        try:
            await record.withhold_read(correction[1], correction[2])
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            logger.warning("could not correct undelivered read %s (%s)", record.call_id, type(exc).__name__)
        else:
            self._read_corrections.pop(record.call_id, None)

    async def _perform_action(
        self, commission_id: str, tool: str, perform, live: Callable[[], bool],
        handing_over: asyncio.Event | None = None,
    ):
        if self._read_corrections:
            await self._correct_undelivered_read(*next(iter(self._read_corrections.values())))
        category = "outside_read" if tool in ("ask_session", "read_session") else "session_action"
        kind = "working_memory" if tool in ("space_brief", "note_lesson") else "session_action"
        scope = SessionActionScope("host:session", tool, commission_id)
        reads = tool in ("list_sessions", "read_session", "space_brief")
        record = None
        grant = None
        try:
            async with call_audit.call(self._ledger, commission_id, kind, tool) as record:
                if not live():
                    record.status = "denied"
                    raise RuntimeError("the originating run has ended")
                decision = await self._permissions.check(commission_id, category, scope=scope, hold_once=True)
                grant = decision.grant_id
                record.grant_id = self._permissions.authorization_ref(grant)
                if not (decision.allow and self._permissions.grant_active(grant) and live()):
                    record.status = "denied"
                    raise RuntimeError(decision.reason or "the originating run has ended")
                try:
                    action = _SessionAction(record, lambda: live() and self._permissions.grant_active(grant), handing_over)
                    result = await perform(action)
                except RuntimeError as exc:
                    if exc.args == (DENIED_BY_SETTINGS,):
                        record.status = "denied"
                    raise
                delivers_sync = reads or (tool == "ask_session" and record.scope_ref == "main")
                if delivers_sync and (not live() or not self._permissions.grant_active(grant)):
                    record.status, record.reason = "denied", "delivery_revoked"
                    raise RuntimeError("session records could not be delivered")
            delivers_sync = reads or (tool == "ask_session" and record.scope_ref == "main")
            if delivers_sync:
                if not record.closed:
                    raise RuntimeError("session records could not be audited")
                # Closing the row also awaited SQLite. Check again before releasing the result.
                tainted_main = (
                    tool == "ask_session"
                    and record.scope_ref == "main"
                    and (
                        commission_id in self._tainted_commissions
                        or (self._session_of.get(commission_id) or "") in self._tainted_sessions
                        or bool(self._pending_input_taint.get(commission_id))
                    )
                )
                if not live() or not self._permissions.grant_active(grant) or tainted_main:
                    await self._correct_undelivered_read(
                        record,
                        "denied",
                        "tainted_before_delivery" if tainted_main else "delivery_revoked",
                    )
                    raise RuntimeError("session records could not be delivered")
            return result
        except asyncio.CancelledError:
            delivers_sync = reads or (tool == "ask_session" and record is not None and record.scope_ref == "main")
            if delivers_sync and record is not None and record.closed and record.status == "completed":
                await self._correct_undelivered_read(record, "cancelled")
            raise
        finally:
            self._permissions.release_grant(grant)

    def set_orchestrator_judge(self, judge: Callable[..., Awaitable[str | None]] | None) -> None:
        """Set what asks the small model where a commission belongs (``LexicalDecisionModel.belongs``).

        Without one, a commission whose words neither name nor clearly
        match what is there is a new loose one, and no model is asked.
        """
        self.families.set_judge(judge)

    def set_beside_judge(self, judge: Callable[[str, str, str, list[str]], Awaitable[bool | None]] | None) -> None:
        """Set what tells whether a commission goes on with what a busy member is at (``LexicalDecisionModel.goes_on_with``).

        It is given what was dispatched, the user's words (with what they said
        to it since), the member's name and what it has under way. Asked once,
        before the user is asked whether another member is to do it, or one is
        opened for it with nobody asked (``_beside``). Without one, the words
        alone tell it (``orchestrator.apart_from``).
        """
        self._beside_judge = judge

    def set_side_question_judge(self, judge: Callable[[str, str, str], Awaitable[bool | None]] | None) -> None:
        """Set what tells whether a commission is a side question (``LexicalDecisionModel.side_question``).

        It is given what was dispatched, the user's words (with what they
        said to it since), and the question the session waits for the user
        to answer, if any. Without one, no commission is carried on in a
        copy of its session: each waits for the session.
        """
        self._side_question_judge = judge

    def set_waker(self, waker: Any) -> None:
        """Set what is told that something waits to be handed to a session (``wakes.SessionWakes``)."""
        self._waker = waker

    def set_cross_session_hooks(
        self,
        *,
        memory_bridge: Any = None,
        governance: Any = None,
        deliver_dialogue_note: Any = None,
    ) -> None:
        """Attach host hooks for ``ask_session('main')``, ``dialogue`` note delivery, and dynamic limits."""
        if memory_bridge is not None:
            self._memory_bridge = memory_bridge
        if governance is not None:
            self._governance = governance
        if deliver_dialogue_note is not None:
            self._deliver_dialogue_note = deliver_dialogue_note

    def set_cron(self, cron: Any) -> None:
        """Set the built-in CronScheduler backing the on-demand ``cron`` tool."""
        self._cron = cron

    def set_deferred_queue_notifier(self, notify: Callable[[], None] | None) -> None:
        """Set a callback invoked when a queued commission is deferred or awaits retryable cancel."""
        self._on_deferred_queue = notify

    def has_deferred_queued(self) -> bool:
        """Return whether any queued commission is deferred awaiting resumption or retryable cancel."""
        return bool(self._deferred_queued)

    def poke_queue(self) -> None:
        """Re-scan the commission queue when a deferred pause condition clears."""
        if self._queue and not self._closed:
            self._spawn(self._start_next())

    def _requeue_deferred(
        self,
        commission_id: str,
        session_id: str,
        *,
        prompt: str | None,
        still_wanted: Callable[[], bool] | None,
        still_ready: Callable[[], bool] | None,
        extra_carried: Sequence[str] = (),
        keep_session_open: bool = False,
    ) -> bool:
        """Return a temporarily paused cron commission to the front of the queue without cancelling it.

        Returns False when the manager is already closed and the commission could
        not be re-queued; callers must then terminate the commission explicitly.
        """
        if not keep_session_open:
            self._discard(commission_id)
            if self._held_by.get(session_id) == commission_id:
                del self._held_by[session_id]
        if self._closed:
            return False
        if still_wanted is not None:
            self._queued_wanted[commission_id] = still_wanted
        if still_ready is not None:
            self._queued_ready[commission_id] = still_ready
        if prompt is not None:
            self._resume[commission_id] = prompt
        if extra_carried:
            self._carried[commission_id] = [*extra_carried, *self._carried.get(commission_id, [])]
        self._deferred_queued.add(commission_id)
        if commission_id not in self._queue:
            self._queue.appendleft(commission_id)
        if self._on_deferred_queue is not None:
            self._on_deferred_queue()
        return True

    def _kick_waker(self) -> None:
        if self._waker is not None:
            self._waker.kick()

    async def _choose_runtime(
        self, commission: Commission, model: Any, begun_in: str | None, *, builtin_only: bool = False
    ) -> tuple[str, Any, str | None]:
        """Return the runtime a commission's task agent is started in; see ``runtimes.py``.

        Its name, the runtime, and, when the commission was to run in dsh
        and runs in the built-in runtime instead, why. With
        ``builtin_only`` it is the built-in runtime and dsh is not asked:
        for a session whose preset caps its requests, which the host
        cannot count in dsh. That is where such a session belongs, so no
        reason is given for it.
        """
        if builtin_only:
            if self._pump is None:
                self._pump = asyncio.ensure_future(self._pump_events())
            return RUNTIME_BUILTIN, self._runtimes.builtin(), None
        parent_runtime = None
        if commission.parent_id is not None:
            # Where the task agent that started it runs: told by the ledger,
            # since that one's session may have been closed meanwhile.
            parent = await self._ledger.get(commission.parent_id)
            parent_runtime = parent.runtime if parent is not None else None
        chosen = await self._runtimes.choose(model, begun_in=begun_in, parent_runtime=parent_runtime)
        if self._pump is None:
            self._pump = asyncio.ensure_future(self._pump_events())
        return chosen

    def _track_external_taint(self, event: dict[str, Any]) -> None:
        """Record external-source taint synchronously as soon as a tool event is emitted."""
        kind = event.get("type")
        if kind not in ("tool_start", "tool_end"):
            return
        spoken_of = str(event.get("session_id") or "")
        if not spoken_of:
            return
        commission_id = self._held_by.get(spoken_of, "")
        if not commission_id:
            return
        if kind == "tool_start":
            tool_name = str(event.get("tool_name") or "")
            target_name = extract_capability_target(event.get("args"))
            if is_external_taint_tool(tool_name, target_name):
                call_id = str(event.get("tool_call_id") or "")
                self._pending_external_calls.setdefault(commission_id, {})[call_id] = (
                    tool_name,
                    target_name,
                )
        else:
            pending_ext = self._pending_external_calls.get(commission_id)
            if pending_ext is None:
                return
            call_id = str(event.get("tool_call_id") or "")
            matched_ext = pending_ext.pop(call_id, None)
            if matched_ext is None and not call_id:
                tool_name = str(event.get("tool_name") or "")
                for key_id, pair in list(pending_ext.items()):
                    if pair[0] == tool_name:
                        matched_ext = pending_ext.pop(key_id)
                        break
            if not pending_ext:
                self._pending_external_calls.pop(commission_id, None)
            if matched_ext is not None and not event.get("is_error"):
                self._mark_tainted(commission_id, spoken_of)

    def _bump_session_taint_gen(self, session_id: str) -> int:
        """Advance a session's clear generation and drop any stale pre-clear taint state."""
        self._session_taint_seq += 1
        gen = self._session_taint_seq
        self._session_taint_gen[session_id] = gen
        self._tainted_sessions.discard(session_id)
        self._unpersisted_tainted_sessions.pop(session_id, None)
        return gen

    def _spawn_persist_session_taint(self, session_id: str, tainted: bool, *, gen: int) -> None:
        """Spawn ``_persist_session_taint`` with reference-counted tracking for safe pruning."""
        release_taint = RefCountFence(self._taint_persisting).acquire(
            session_id,
            on_zero=lambda: self._prune_idle_session_state(session_id),
        )
        try:
            task = self._spawn(self._persist_session_taint(session_id, tainted, gen=gen))
        except BaseException:
            release_taint()
            raise
        task.add_done_callback(release_taint)

    def _is_session_idle_for_prune(self, session_id: str) -> bool:
        """Return True when ``session_id`` has no live runtime slot, hold, compaction, or copy."""
        if (
            session_id in self._held_by
            or session_id in self._clearing
            or session_id in self._compacting
            or session_id in self._idle_over
            or session_id in self._copying_from
            or session_id in self._held
        ):
            return False
        return not any(live.session_id == session_id for live in self._sessions.values())

    def _prune_idle_session_state(self, session_id: str | None) -> None:
        """Prune per-session book-keeping entries once the session is idle and settled."""
        if not session_id or not self._is_session_idle_for_prune(session_id):
            return
        if (
            self._usage_writes_for.get(session_id, 0) == 0
            and self._usage_lock_refs.get(session_id, 0) == 0
            and not any(key[0] == session_id for key in self._usage_owed)
            and not any(key[0] == session_id for key in self._usage_put_off)
        ):
            lock = self._usage_locks.get(session_id)
            if lock is None or not lock.locked():
                self._usage_locks.pop(session_id, None)
                self._context_written.pop(session_id, None)
        if (
            self._taint_persisting.get(session_id, 0) == 0
            and session_id not in self._tainted_sessions
            and session_id not in self._unpersisted_tainted_sessions
        ):
            self._session_taint_gen.pop(session_id, None)

    def _prune_terminal_session_of(self, commission_id: str, session_id: str | None = None) -> None:
        """Remove a terminal commission's ``_session_of`` entry once it is no longer held or in hand."""
        if (
            commission_id in self._sessions
            or commission_id in self._queue
            or commission_id in self._taking_up
            or commission_id in self._requeueing
        ):
            return
        sid = session_id or self._session_of.get(commission_id)
        if sid and self._held_by.get(sid) == commission_id:
            return
        self._session_of.pop(commission_id, None)

    def _mark_tainted(self, commission_id: str, session_id: str | None = None) -> None:
        """Record external-source taint on a commission and persist it onto its session."""
        self._tainted_commissions.add(commission_id)
        sid = session_id or self._session_of.get(commission_id)
        if not sid:
            live = self._sessions.get(commission_id)
            if live is not None:
                sid = live.session_id
        if sid:
            gen = self._session_taint_gen.get(sid, 0)
            self._tainted_sessions.add(sid)
            # Record before spawning so a task cancelled during shutdown before it
            # enters ``except Exception`` is still flushed before the ledger closes.
            self._unpersisted_tainted_sessions[sid] = gen
            if not self._closed:
                self._spawn_persist_session_taint(sid, True, gen=gen)

    async def _inherit_pr_followup_taint(self, commission_id: str, session_id: str, earlier_id: str) -> None:
        """Persist the earlier task's taint before handing its context to the PR worker."""
        earlier = await self._ledger.get(earlier_id)
        if earlier is None:
            return
        if self._is_externally_tainted(earlier) or await self._ledger.commission_is_space_tainted(
            earlier_id, include_descendants=True,
        ):
            if await self._ledger.update_session(session_id, space_tainted=1) is None:
                raise RuntimeError("the session receiving the PR follow-up is no longer on record")
            self._tainted_sessions.add(session_id)
            self._tainted_commissions.add(commission_id)

    async def _persist_session_taint(
        self, session_id: str, tainted: bool, *, gen: int | None = None
    ) -> None:
        expected_gen = self._session_taint_gen.get(session_id, 0) if gen is None else gen
        if tainted and self._session_taint_gen.get(session_id, 0) != expected_gen:
            if self._unpersisted_tainted_sessions.get(session_id) == expected_gen:
                self._unpersisted_tainted_sessions.pop(session_id, None)
            return
        try:
            await self._ledger.update_session(session_id, space_tainted=1 if tainted else 0)
            if tainted:
                if self._session_taint_gen.get(session_id, 0) != expected_gen:
                    if session_id not in self._tainted_sessions:
                        await self._ledger.update_session(session_id, space_tainted=0)
                elif self._unpersisted_tainted_sessions.get(session_id) == expected_gen:
                    self._unpersisted_tainted_sessions.pop(session_id, None)
            elif self._unpersisted_tainted_sessions.get(session_id) == expected_gen:
                self._unpersisted_tainted_sessions.pop(session_id, None)
        except Exception:  # noqa: BLE001 - best-effort persistence; in-memory set stays authoritative
            if tainted and self._session_taint_gen.get(session_id, 0) == expected_gen:
                self._unpersisted_tainted_sessions[session_id] = expected_gen
            logger.warning("persisting session taint for %s failed", session_id, exc_info=True)

    def _on_runtime_event(self, event: dict[str, Any]) -> None:
        """Enqueue a runtime event after applying synchronous external-source taint tracking."""
        sid = event.get("session_id")
        if isinstance(sid, str):
            listener = self._dialogue_listeners.get(sid)
            if listener is not None:
                listener(event)
                return
            if sid in self._closed_dialogue_sessions and sid not in self._service:
                if event.get("type") == "ended" and event.get("reason") == "closed":
                    self._closed_dialogue_sessions.pop(sid, None)
                return
        self._track_external_taint(event)
        self._events.put_nowait({**event, "_taint_tracked": True})

    def register_dialogue_listener(
        self,
        session_id: str,
        listener: Callable[[dict[str, Any]], None],
        *,
        budget_state: dict[str, Any] | None = None,
    ) -> None:
        """Route built-in runtime events and pre-request budget checks for a silent dialogue session."""
        self._closed_dialogue_sessions.pop(session_id, None)
        self._dialogue_listeners[session_id] = listener
        if budget_state is not None:
            self._dialogue_budget[session_id] = budget_state

    def unregister_dialogue_listener(self, session_id: str) -> None:
        """Stop routing runtime events and budget checks for ``session_id`` to a dialogue listener."""
        self._dialogue_listeners.pop(session_id, None)
        self._dialogue_budget.pop(session_id, None)
        # Keep a bounded tombstone so late trailing events (e.g. EndedEvent(reason='closed'))
        # emitted after runtime.close() do not accumulate unconsumed in self._events.
        self._closed_dialogue_sessions.pop(session_id, None)
        self._closed_dialogue_sessions[session_id] = None
        while len(self._closed_dialogue_sessions) > 512:
            self._closed_dialogue_sessions.pop(next(iter(self._closed_dialogue_sessions)), None)

    def dialogue_runtime(self) -> Any:
        """Return the built-in runtime shared with dialogue sessions (lazy-created on first use)."""
        return self._runtimes.builtin()

    def set_platform_dialogue_models(self, router: Any) -> None:
        """Host-only native character routing, also used by idle compaction."""
        self._platform_dialogue_models = router

    async def resolve_dialogue_model(
        self,
        session: Session,
        *,
        max_output_tokens: int,
        request_timeout_seconds: float,
    ) -> tuple[Any, bool, dict[str, Any]]:
        """Resolve a bounded ``ModelConfig`` for a dialogue session.

        Returns ``(model_config_or_none, is_free, session_model_columns)``.
        Routes through ``session_model(session, record=True)`` so per-session
        model overrides (``set_model``) and previously
        settled model identities are honored consistently across turns. Registered
        native platforms default to the host-owned character route, without
        exposing ``conversation``/``vision`` tiers to third-party plugins.
        """
        choice = await self.session_model(session, record=True)
        if choice.config is None:
            return None, bool(choice.free), choice.columns()
        cfg = {
            **choice.config,
            "max_output_tokens": int(max_output_tokens),
            "request_timeout_seconds": float(request_timeout_seconds),
            "max_retries": 0,
        }
        if cfg.get("supports_images", True) and not await self._sees_images(cfg):
            cfg["supports_images"] = False
        model_cfg = await self._model_of(cfg, resolve_fallback=False)
        return model_cfg, bool(choice.free), choice.columns()

    async def dialogue_model_capabilities(self, session: Session | None, *, channel_kind: str = "") -> dict[str, Any]:
        """Return read-only readiness, image-input capability, and billing status for a Messenger session."""
        if session is not None:
            choice = await self.session_model(session, record=False)
        else:
            choice = (await self._platform_dialogue_models.choice_for_channel(channel_kind)
                      if self._platform_dialogue_models is not None and channel_kind else None)
            if choice is None:
                choice = await self._new_session_model("messenger")
        if choice.config is None:
            return {
                "ready": False,
                "supports_images": False,
                "free": False,
                "custom_slot": False,
                "reason": "character_api_not_ready" if choice.tier == "conversation" else "agent_api_not_ready",
            }
        supports_images = bool(choice.config.get("supports_images", True))
        if supports_images:
            supports_images = await self._sees_images(choice.config)
        return {
            "ready": True,
            "supports_images": bool(supports_images),
            "free": bool(choice.free),
            "custom_slot": not bool(choice.agent),
            "reason": "",
        }

    async def record_dialogue_model_capability(
        self,
        *,
        base_url: Any,
        model: Any,
        event: dict[str, Any],
    ) -> None:
        """Persist what a dialogue session learned about its resolved model (image refusal / context window)."""
        if self._model_capabilities is None or not model:
            return
        window = event.get("context_window")
        if window is not None:
            try:
                if await self._model_capabilities.note_context_window(base_url, model, window):
                    logger.info(
                        "dialogue task agent model %s states a window of %s tokens; used from now on",
                        model,
                        window,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - learned again from the next refusal
                logger.warning("remembering the window of the dialogue task agent model failed", exc_info=True)
        if event.get("supports_images") is False and event.get("lasting") is not False:
            try:
                if await self._model_capabilities.note_images_refused(base_url, model, event.get("reason")):
                    logger.info(
                        "dialogue task agent model %s takes no pictures; future image inputs will be skipped",
                        model,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - learned again from the next refusal
                logger.warning("remembering that the dialogue task agent model takes no pictures failed", exc_info=True)

    async def check_dialogue_quota(self, session_id: str, *, free: bool) -> tuple[bool, str]:
        """Pre-check free daily quota and per-run usage limits before starting a dialogue turn."""
        if not free:
            return True, ""
        now = self._ledger._clock()
        if bool(getattr(self, "_quota_out", False)) and now < float(getattr(self, "_quota_asked_again_at", 0.0)):
            return False, "quota_exhausted"
        if self._quota_check is not None:
            try:
                allowed = bool(await self._quota_check(f"dialogue:{session_id}"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail safe to fallback when quota check cannot complete
                return False, "quota_exhausted"
            if not allowed:
                self._note_quota(False, now=now)
                return False, "quota_exhausted"
        return True, ""

    def record_dialogue_error(self, *, model: str = "", summary: bool = False) -> None:
        """Forward a failed dialogue-channel model request into the host ``TokenTracker``."""
        self._record_token_tracker_error(
            model=model or "task_agent_messenger",
            call_type="task_agent_messenger_compact" if summary else "task_agent_messenger",
        )

    async def record_dialogue_usage(
        self,
        session_id: str,
        *,
        free: bool,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_write: int = 0,
        cache_write_1h: int | None = None,
        context_tokens: int | None = None,
        count_request: bool = True,
        base_url: Any = None,
        model: Any = None,
        request_started_at: float | None = None,
        prefix_changed: bool = False,
        summary: bool = False,
        fallback: bool = False,
        fallback_model: str = "",
    ) -> bool:
        """Record dialogue turn usage on the session row and account against free quota when metered.

        Also feeds prompt-cache hit/miss observations into ``ModelCapabilityStore``
        so dialogue sessions benefit from learned prompt-cache TTL scheduling.
        Returns False if the free quota has been exhausted so the turn can halt cleanly.
        """
        resolved_model = (fallback_model if fallback and fallback_model else str(model or "")) or "task_agent_messenger"
        self._record_token_tracker_usage(
            {
                "input": input_tokens,
                "output": output_tokens,
                "cache_read": cache_read,
                "cache_write": cache_write,
            },
            model=resolved_model,
            call_type="task_agent_messenger_compact" if summary else "task_agent_messenger",
        )
        try:
            await self._ledger.add_usage(
                session_id=session_id,
                commission_id=None,
                requests=1 if count_request else 0,
                tokens_in=max(0, int(input_tokens)),
                tokens_out=max(0, int(output_tokens)),
                cache_read=max(0, int(cache_read)),
                cache_write=max(0, int(cache_write)),
                context_tokens=context_tokens,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort ledger accounting
            logger.debug("recording dialogue session usage failed for %s", session_id, exc_info=True)
        still_allowed = True
        if free:
            now = self._ledger._clock()
            explicit_denial = False
            if count_request and self._meter is not None:
                try:
                    if not await self._meter(f"dialogue:{session_id}"):
                        still_allowed = False
                        explicit_denial = True
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - fail safe for this turn without latching midnight lockout
                    still_allowed = False
            metered_input = max(0, int(input_tokens)) + max(0, int(cache_write))
            metered_output = max(0, int(output_tokens))
            if self._token_meter is not None and (metered_input > 0 or metered_output > 0):
                try:
                    if not await self._token_meter(
                        f"dialogue:{session_id}",
                        metered_input,
                        metered_output,
                    ):
                        still_allowed = False
                        explicit_denial = True
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - fail safe for this turn without latching midnight lockout
                    still_allowed = False
            if explicit_denial:
                self._note_quota(False, now=now)
        # Observe prompt-cache TTL only AFTER ledger usage and free quota metering commit,
        # so turn-deadline cancellation during capability-store locking cannot drop billing.
        if count_request and not fallback and self._model_capabilities is not None and model:
            await self._observe_prompt_cache_ttl(
                session_id,
                base_url=base_url,
                model_name=model,
                cache_read=cache_read,
                cache_write=cache_write,
                cache_write_1h=cache_write_1h,
                request_started_at=request_started_at,
                prefix_changed=prefix_changed,
            )
        return still_allowed

    async def _pump_events(self) -> None:
        """Handle runtime events one at a time, in the order they arrived."""
        while True:
            event = await self._events.get()
            try:
                reached = event.get(_REACHED)
                if reached is not None:
                    # Not a runtime's word: someone waits to know that
                    # everything said before this has been handled.
                    if not reached.done():
                        then = event.get(_THEN)
                        if then is not None:
                            # Done here, between two events: what it
                            # sees is as things stand at this point.
                            then()
                        reached.set_result(None)
                    continue
                await self._handle(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad event must not stop the rest
                logger.exception("handling runtime event %s failed", event.get("type"))
            finally:
                self._events.task_done()

    async def settle(self) -> None:
        """Wait until every event received so far has been handled."""
        await self._events.join()
        if self._space_read_tasks:
            await asyncio.gather(*list(self._space_read_tasks), return_exceptions=True)

    def _mark(self, then: Callable[[], None] | None = None) -> "asyncio.Future[None] | None":
        """Mark where what the runtimes have said up to now ends; None when nothing handles what they say.

        Not a coroutine: the mark is where it is put, with nothing
        awaited before. ``then`` is called at that very point by
        whoever handles the events, before what was said after it is
        handled (and not at all once nobody waits for the mark).
        """
        if self._pump is None or self._pump.done():
            return None
        reached: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._events.put_nowait({_REACHED: reached, _THEN: then})
        return reached

    async def _reach(self, reached: "asyncio.Future[None] | None", within: float = _CAUGHT_UP_SECONDS) -> None:
        """Wait until a mark is reached, and no longer than a moment."""
        if reached is None:
            return
        try:
            await asyncio.wait_for(reached, within)
        except asyncio.TimeoutError:
            logger.warning("the runtime's events were not caught up with in time; going on")

    async def _caught_up(self, within: float = _CAUGHT_UP_SECONDS) -> None:
        """Wait until what the runtimes have said up to now is handled, and no longer than a moment.

        For a callback of a session whose answer depends on what the
        session said just before: a runtime's events are handled one at a
        time, in a task of their own, and a callback is not one of them.
        Unlike ``settle`` this does not wait for what is said meanwhile.
        """
        await self._reach(self._mark(), within)

    # -- starting ---------------------------------------------------------

    async def submit(
        self,
        commission: Commission,
        *,
        candidate_plugin_ids: Any = (),
        wait: bool = True,
        still_wanted: Callable[[], bool] | None = None,
        queued_still_wanted: Callable[[], bool] | None = None,
        queued_still_ready: Callable[[], bool] | None = None,
        on_handoff: Callable[[], None] | None = None,
        on_launch_result: Callable[[bool, bool], Awaitable[None]] | None = None,
        room_to_work: Callable[[Commission], Awaitable[bool]] | None = None,
    ) -> bool:
        """Hand a commission to a task agent: now if a place is free, else when one is.

        With ``wait`` False a commission that finds no free place is failed
        instead of queued. Returns whether it was started or queued.

        ``still_wanted`` is asked once its session is made ready, which
        takes a moment, and before it takes a place or is queued, with
        nothing awaited in between: a commission that is not wanted
        any more (NekoPower was switched off meanwhile) is neither
        started nor queued, and is left as it is for whoever handed
        it over to say what became of it.

        ``room_to_work`` is asked just before, once it is known which
        project the commission is for and where it is worked on: whether
        the disks have room for it. A commission without room is neither
        started nor queued; who is asked has said what became of it.
        """
        self._candidates[commission.id] = tuple(str(item) for item in candidate_plugin_ids)
        # How often everything was stopped before it is given a session, which waits for a
        # good deal: should that fail after a stop, it is no start that failed after it.
        stops_seen = self._starts_forgotten
        stops = self._idle_stops
        if commission.route != "task_agent":
            await self._ledger.update(commission.id, route="task_agent")
        # Whether it was told apart from what the member it went to works on (``_give_session``):
        # kept here, and on record only once it is queued behind that member (``_try_beside``).
        apart: str | None = None
        if not self._closed:
            try:
                commission = await self._out_of_copy(commission)
                try:
                    commission = await self._give_session(commission)
                except _LeaderAsk as ask:
                    # Work nobody waits beside (a scheduled run, whose claim is let go of as soon
                    # as this returns), and what is no longer wanted, is not held for a question:
                    # placed as in a project that is to have no leader, with nobody asked.
                    unattended = (
                        commission.source == "cron" or on_launch_result is not None or on_handoff is not None
                        or queued_still_wanted is not None or queued_still_ready is not None
                    )
                    if not unattended and (still_wanted is None or still_wanted()):
                        raise
                    self._leader_rulings[commission.id] = (False, ask.wanted)
                    try:
                        commission = await self._give_session(commission)
                    finally:
                        self._leader_rulings.pop(commission.id, None)
                apart = self._apart.pop(commission.id, None)
            except asyncio.CancelledError:
                self._excerpts.pop(commission.id, None)
                self._apart.pop(commission.id, None)
                raise
            except _LeaderAsk as ask:
                # It starts nowhere until the user said whether its project gets a leader, and is
                # handed over again then (``_ask_for_leader``). On record as asked about from
                # here, with nothing awaited between: whoever stops it meanwhile takes that back.
                self._asking_beside[commission.id] = _Beside("", asyncio.get_running_loop().create_future(), stays=True)
                self._leader_asks[commission.id] = (commission.lanlan_name, str(ask.wanted.project))
                self._spawn(
                    self._ask_for_leader(
                        commission.id, ask.wanted, still_wanted,
                        # As it was handed over, so it is handed over again once the user said.
                        again={
                            "wait": wait, "queued_still_wanted": queued_still_wanted,
                            "queued_still_ready": queued_still_ready, "on_handoff": on_handoff,
                            "on_launch_result": on_launch_result, "room_to_work": room_to_work,
                        },
                    )
                )
                return True
            except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
                logger.warning("giving commission %s a session failed: %s", commission.id, exc)
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                await self._fail(
                    commission.id, f"the task agent could not be started: {exc}", said="start", detail=str(exc),
                    stops_seen=stops_seen,
                )
                if on_launch_result is not None:
                    try:
                        await asyncio.shield(on_launch_result(False, False))
                    except Exception:  # noqa: BLE001 - finalizer never masks launch outcome
                        logger.warning("launch result callback failed for %s", commission.id, exc_info=True)
                return False
        # (Not asked about what is no longer wanted: that is said of it below, and no disk is the reason.)
        if (
            room_to_work is not None and not self._closed and (still_wanted is None or still_wanted())
            and not await room_to_work(commission)
        ):
            self._candidates.pop(commission.id, None)
            self._excerpts.pop(commission.id, None)
            self._session_of.pop(commission.id, None)
            return False
        # Before the looks below, which nothing awaited may come between.
        await self._read_limit()
        if self._closed:
            self._candidates.pop(commission.id, None)
            self._excerpts.pop(commission.id, None)
            self._session_of.pop(commission.id, None)
            await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
            return False
        if still_wanted is not None and not still_wanted():
            self._candidates.pop(commission.id, None)
            self._excerpts.pop(commission.id, None)
            self._session_of.pop(commission.id, None)
            return False
        self._new_work_in(self._session_of.get(commission.id), stops)
        # Up to when it was filed, which is when the sentence was dispatched.
        # (Kept then already for one that was filed by the task brain.)
        self._keep_excerpt(commission, upto=commission.created_at)
        placed = self._take_place(commission.id)
        if not placed and wait:
            # Settled before it is queued (``_settle_for_the_queue``). That
            # waits: whether it is still wanted is asked again after it, and
            # a place that came free meanwhile is taken.
            # On record as on its way into the queue for as long as anything
            # is awaited: from here to the queue nothing is.
            with ActiveSetFence(self._settling_for_queue).hold(commission.id):
                await self._settle_for_the_queue(commission.id)
                queueable = await self._still_queueable(commission.id)
                # A raise may have run out while it was settled: read before the looks below.
                await self._read_limit()
            stopped = commission.id in self._stopped_while_settling
            self._stopped_while_settling.discard(commission.id)
            if stopped or not queueable:
                # Over meanwhile (cancelled with everything else, say), when
                # nothing could find it to stop it: not queued.
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                self._session_of.pop(commission.id, None)
                return False
            if self._closed:
                # Shut down meanwhile: what was queued then has been seen to,
                # and this would wait in the queue for nobody.
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                self._session_of.pop(commission.id, None)
                await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                return False
            if still_wanted is not None and not still_wanted():
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                self._session_of.pop(commission.id, None)
                return False
            placed = self._take_place(commission.id)
        if not placed:
            if not wait:
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                self._session_of.pop(commission.id, None)
                await self._ledger.transition(commission.id, "failed", reason=_NO_PLACE_REASON)
                return False
            if on_handoff is not None:
                on_handoff()
            if queued_still_wanted is not None:
                self._queued_wanted[commission.id] = queued_still_wanted
            if queued_still_ready is not None:
                self._queued_ready[commission.id] = queued_still_ready
            self._queue.append(commission.id)
            queued: dict[str, Any] = {"ahead": len(self._queue) - 1}
            holder = self._held_by.get(self._session_of.get(commission.id, ""))
            if holder is not None and holder != commission.id:
                # Its session is at work on another commission: it is next
                # after that one, however many places are free.
                queued["behind"] = holder
            try:
                await self._ledger.append_event(commission.id, "queued", queued)
            except Exception:  # noqa: BLE001 - the note is for showing; the commission is queued
                # Told as a handing over that failed, it would be put down
                # as failed while it still has its place in the queue, and
                # be started from there later.
                logger.warning("noting that commission %s is queued failed", commission.id, exc_info=True)
            # Queued behind another commission of its session: it may be
            # carried on in a copy of the session meanwhile. Where it is not
            # looked at for that, or is not carried on after all, another
            # member may do it beside that session's (``_try_beside``).
            if apart is not None:
                self._apart[commission.id] = apart
            if not self._try_carry_on(commission):
                self._try_beside(commission.id)
            return True
        # Started as a task of its own: whoever handed the commission over may
        # be cancelled (the host shutting down), and a session half set up
        # would then belong to nobody.
        if on_handoff is not None:
            on_handoff()
        if commission.source in ("ask", "cron") and still_wanted is not None:
            return await asyncio.shield(
                self._spawn(
                    self._launch(
                        commission.id,
                        still_wanted=still_wanted,
                        on_launch_result=on_launch_result,
                    )
                )
            )
        await asyncio.shield(self._spawn(self._launch(commission.id, on_launch_result=on_launch_result)))
        return True

    def _spawn(self, work: Awaitable[Any]) -> asyncio.Task[Any]:
        """Run starting work as a task that shutting down waits for."""
        task = asyncio.ensure_future(work)
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        return task

    def _take_place(self, commission_id: str) -> bool:
        """Take a place for a commission, or return False when none is free.

        Checking and taking happen with no await in between, so callers that
        run at the same time cannot together go over the limit. Nothing gets a
        place once the manager is closed.

        A place is a session open in a runtime, and with it the commission
        takes hold of its session: none is free while another commission
        holds that session, whatever the limit says. The caller has made
        the commission's session known (``_give_session``).
        """
        session_id = self._session_of.get(commission_id)
        if session_id is None or not self._session_free_for(commission_id):
            return False
        if self._closed or commission_id in self._sessions or len(self._sessions) >= self.limit:
            return False
        self._sessions[commission_id] = _Session(commission_id, session_id=session_id, stops_seen=self._starts_forgotten)
        self._held_by[session_id] = commission_id
        # It is no longer idle. (One that is being summed up right now is
        # cut short where the commission is started, ``_start``.)
        self._drop_idle_timer(session_id)
        return True

    def _session_free_for(self, commission_id: str) -> bool:
        """Whether a commission's session is held by no other commission."""
        session_id = self._session_of.get(commission_id, "")
        if commission_id in self._asking_beside:
            # The user is asked whether another member is to do it, or one is being made for
            # it: it starts nowhere until that is settled (``_beside``), whoever looks, and
            # however free its session is by then.
            return False
        if self._handing_back_to.get(session_id):
            # A commission a copy handed back is being put back in its place
            # among those that wait for the session (``_handed_back``).
            return False
        if session_id in self._merging:
            # Its member is being merged into another, whose commission this is in a moment (``merge``).
            return False
        holder = self._held_by.get(session_id)
        if holder is not None and holder != commission_id:
            return False
        # One task agent that writes files works in a project's own
        # directory at a time: another member that does waits until that
        # one's commission is over. Those that read only do not wait, nor
        # does the leader, nor one that works in a git worktree of its own
        # (it is not noted as one that writes there, ``_note_writer``).
        where = self._writes_in.get(session_id)
        if where is not None:
            if where[0] in self._noting:
                # Who changes files in its project is being worked out: it waits until that is known.
                return False
            for other, held in self._held_by.items():
                theirs = self._writes_in.get(other)
                # (A member and the task agents it started are one: they work on its commission.)
                if other != session_id and held != commission_id and theirs is not None:
                    if theirs[0] == where[0] and theirs[1] != where[1]:
                        return False
        return True

    def _in_hand(self, commission_id: str) -> bool:
        """Whether a commission has a place, waits for one, or is on its way to one."""
        return (
            commission_id in self._sessions
            or commission_id in self._queue
            or commission_id in self._requeueing
            or commission_id in self._taking_up
        )

    def _in_hand_for(self, commission_id: str, session_id: str) -> bool:
        """Whether a commission holds a place, waits for one, or is on its way to one in ``session_id``."""
        live = self._sessions.get(commission_id)
        if live is not None and live.session_id == session_id:
            return True
        if self._session_of.get(commission_id) != session_id:
            return False
        return (
            commission_id in self._queue
            or commission_id in self._requeueing
            or commission_id in self._taking_up
        )

    async def _out_of_copy(self, commission: Commission) -> Commission:
        """Give a commission filed for a copy that carried another one on the session the copy was made of instead.

        Such a copy answered one side question and is not gone on in
        (``_carry_on_in_copy``): what follows that up, which names the
        copy (``TaskBrain._second_round``), goes to the session itself,
        which is told what came of it (``TASK_AGENT_COMMISSION_CONTINUES_IN_COPY``).
        Should the session be busy and this be a side question as well, it
        is answered in a new copy, of the session as it stands by then.
        """
        if not commission.session_id or not _carried_on(commission):
            return commission
        place = await self._ledger.get_session(commission.session_id)
        if place is None or place.kind != "fork" or not place.forked_from:
            return commission
        if not await self._ledger.carried_on_in(place.id) or await self._ledger.has_event(commission.id, "carried_on_in_copy"):
            # A copy made by other means, or the one this commission is
            # carried on in itself.
            return commission
        moved = await self._ledger.update(commission.id, session_id=place.forked_from)
        return moved if moved is not None else commission

    async def _give_session(self, commission: Commission) -> Commission:
        """Make known the session a commission is worked on in, giving it one when it has none.

        A commission that names a session keeps it: one that follows
        another up was given that one's session once it was chosen for a
        task agent (``TaskBrain._second_round``), and one that is to be
        worked on in a copy of a session was filed with the copy
        (``fork_session``). Otherwise: a task agent started by another gets a session
        of its own, whose parent is the session of the one that started it;
        a commission filed under a project gets the project's session, the
        one all commissions of that project are worked on in, for this
        character; any other gets a new session. No model is asked.

        A session that is made for a commission takes that commission's id
        as its own, as every session did when a commission and its session
        were one: its directory is named as it always was, and only a
        commission that joins a session another one opened has a session
        id that is not its own.
        """
        from config.nekopower_settings import TASK_AGENT_SESSION_NAME_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        if commission.session_id:
            self._session_of[commission.id] = commission.session_id
            await self._note_writer(commission.session_id)
            return commission
        if commission.pr_delivery_requested:
            commission, session = await self._give_pr_worktree_session(commission)
            self._session_of[commission.id] = session.id
            await self._note_writer(session.id)
            return commission
        if commission.pr_auto_allowed:
            commission = await self._file_under_project(commission)
            if commission.project:
                try:
                    commission, session = await self._give_pr_worktree_session(commission)
                except RuntimeError:
                    # The usual project placement still works if an independent writer cannot be seated.
                    pass
                else:
                    self._session_of[commission.id] = session.id
                    await self._note_writer(session.id)
                    return commission
        if (
            self._space is not None
            and commission.parent_id is None
            and not commission.session_dir
            and commission.started_at is None
        ):
            # One of hers that starts for the first time: where it goes is
            # worked out from what it says and what is there (``families.py``).
            # A project its words name has it, as ever.
            from nekopower.host.families import LeaderWanted

            ruled = self._leader_rulings.pop(commission.id, None)
            if ruled is not None:
                # Asked about before (``_ask_for_leader``): placed with what the user said, as
                # things stand by now.
                verdict = ruled[1].verdict
                placed = await self.families.place(commission, verdict, derive=ruled[0], carried=ruled[1])
            else:
                verdict = await self.families.decide(commission)
                placed = await self.families.place(commission, verdict)
            if isinstance(placed, LeaderWanted):
                # A rule would give its project a leader: nothing is given to it until the user said.
                if verdict.members and placed.project:
                    # Task agents that became the project's members with it are its members while
                    # the user is asked: counted as ones that change files from here on, as below.
                    guessed = {member for member in verdict.members if member not in self._writes_in}
                    for member in guessed:
                        self._writes_in[member] = (placed.project, member)
                    await self._note_members(placed.project, {*verdict.members, *self._held_by}, guessed)
                raise _LeaderAsk(placed)
            commission, session = placed
            self._session_of[commission.id] = session.id
            if verdict.apart and verdict.agent:
                # Should it wait for that member, the user may be asked whether another is to do it (``_try_beside``).
                self._apart[commission.id] = verdict.agent
            guessed: set[str] = set()
            if verdict.members and commission.project:
                # Those that became the project's members count as ones that change files from
                # here on, before anything is awaited: each is looked at below, and one that does
                # not is taken off again (at work or not: it was only guessed here).
                guessed = {member for member in verdict.members if member not in self._writes_in}
                for member in guessed:
                    self._writes_in[member] = (commission.project, member)
            if not verdict.members:
                await self._note_writer(session.id)
                return commission
            # Task agents that became a project's members with it: each may be at work, and so may
            # task agents they started, which were none of a project's when they began. Until all
            # of them are noted, none that changes files starts in the project (``_noting``): one
            # that came free meanwhile would start beside one not noted yet.
            await self._note_members(commission.project, {session.id, *verdict.members, *self._held_by}, guessed)
            return commission
        commission = await self._file_under_project(commission)
        # What the session takes, as the first line of its card says until
        # a review writes a better one: what it was made for. No model is
        # asked. (A session that is there already keeps its card.)
        if commission.parent_id is not None:
            parent = await self._ledger.get(commission.parent_id)
            parent_session = await self._ledger.get_session(parent.session_id) if parent is not None else None
            lead = parent_session.name if parent_session is not None else commission.parent_id
            commission, session = await self._ledger.give_session(
                commission.id,
                kind="child",
                name=f"{lead}/{commission.name or commission.id}",
                parent_id=parent_session.id if parent_session is not None else None,
                # The one its starter named; a worker when it named none.
                preset=await self._preset_chosen(commission.id),
                duty=commission.title,
                # One of a leader's team that changes files works in a git worktree (``start_team``).
                seat="tree" if (await self._chosen(commission.id)).get("seat") == "tree" else None,
            )
        elif commission.project and commission.project != DEFAULT_PROJECT:
            commission, session = await self._project_home(commission)
        else:
            commission, session = await self._ledger.give_session(
                commission.id,
                kind="single",
                name=truncate_to_tokens(commission.title, TASK_AGENT_SESSION_NAME_MAX_TOKENS),
                duty=commission.title,
            )
        self._session_of[commission.id] = session.id
        await self._note_writer(session.id)
        # The model it is sent to is settled as the commission starts in it,
        # which is now unless it waits for a place (``_start``).
        return commission

    async def _give_pr_worktree_session(self, commission: Commission) -> tuple[Commission, Session]:
        """Give a PR task a worktree member of a known project."""
        from config.nekopower_settings import PROJECT_MEMBERS_MAX
        from nekopower.host.orchestrator import WORKING_PRESET
        from nekopower.host.paths import same_directory

        commission = await self._file_under_project(commission)
        if self._space is None or not commission.project or commission.project == DEFAULT_PROJECT:
            raise RuntimeError("Name a project with a Git working directory for PR delivery.")
        project, readable = await self._space.read_project(commission.project)
        if not readable or project is None or not project.workdir or not await asyncio.to_thread(Path(project.workdir).is_dir):
            raise RuntimeError("Set the project's Git working directory before requesting PR delivery.")
        if not commission.pr_delivery_requested and not await self.tree_possible(project.name, project.workdir):
            raise RuntimeError("This project cannot currently make a PR worktree.")

        async with self.families.placing:
            members = [
                member for member in await self._ledger.members(commission.lanlan_name, project.name)
                if await self._ledger.session_alive(member)
            ]
            earlier = await self._ledger.get(commission.continues) if commission.continues else None
            if earlier is not None:
                members.sort(key=lambda member: member.id != earlier.session_id)
            for member in members:
                if member.seat != "tree" or not same_directory(member.workdir, project.workdir):
                    continue
                try:
                    changes = (await self._template_of(member)).changes_files
                except RuntimeError:
                    continue
                if changes:
                    moved = await self._ledger.update(commission.id, session_id=member.id, workdir=project.workdir)
                    return moved or commission, member
            if len(members) >= PROJECT_MEMBERS_MAX:
                raise RuntimeError("This project has no free member slot or worktree member for PR delivery.")
            commission = await self._ledger.update(commission.id, workdir=project.workdir) or commission
            name = await self._ledger.member_name(commission.lanlan_name, project.name, project.name)
            return await self._ledger.give_session(
                commission.id, kind="line", name=name, preset=WORKING_PRESET,
                duty=project.description or commission.title, seat="tree",
            )

    async def _project_home(self, commission: Commission) -> tuple[Commission, Session]:
        """Give a commission of a project that was not sent anywhere (``families.py``) its session; returns both.

        One that was started before it had a session, or that names its
        own directory. The leader of its project when that has one; else
        the member last in use that can still be gone on with; else a new
        member. No leader is made here: one that only hands work on is
        made where a project is found to want one (``Families.place``).
        """
        from nekopower.host.orchestrator import WORKING_PRESET

        project = str(commission.project)
        about = await self._project_about(project) or commission.title
        # As where a commission is placed: no leader is made, and no other member named, between the look and the giving.
        async with self.families.placing:
            if await self._ledger.lead_session(commission.lanlan_name, project) is not None:
                return await self._ledger.give_session(commission.id, kind="project", name=project, duty=about)
            for member in await self._ledger.members(commission.lanlan_name, project):
                if await self._ledger.session_alive(member):
                    moved = await self._ledger.update(commission.id, session_id=member.id)
                    return moved or commission, member
            name = await self._ledger.member_name(commission.lanlan_name, project, project)
            return await self._ledger.give_session(
                commission.id, kind="line", name=name, preset=WORKING_PRESET, duty=about
            )

    async def _note_writer(self, session_id: str | None, *, guessed: bool = False, batch: bool = False) -> None:
        """Note whether a session writes files in a project, for one such to work there at a time (``_session_free_for``).

        A member of a project whose preset can change files, with a tool
        that writes or edits one or through the shell
        (``Template.changes_files``), and a task agent such a member
        started that can: noted with the member it works for, which it
        does not wait for, while the members of the project wait for it
        as they wait for the member (a task agent whose stop was not
        seen through may still be at it when the member is over). Not
        the project's leader, which has none of those tools, nor what
        the leader starts, which looks and checks; not a copy, which
        reads. One whose preset cannot be read counts as one that
        changes files. What a session does through ``capability_call``
        (a plugin, a connected service) is not counted, the leader's
        included: it is none of the runtime's tools that work in the
        project's directory, and goes by the permission of its own
        category. A plugin that changes a file of the project does so
        beside whichever member is at work.
        Noted as the project and the member: by project alone do they
        wait, every character's members working in its one directory.
        """
        if not session_id:
            return
        try:
            # Asked again where the ledger cannot be read just now: left unnoted, it would not wait.
            kept = await self._looked(
                lambda: self._ledger.get_session(session_id), what="for whether a session changes files in a project"
            )
            member = kept
            if kept is not None and kept.kind == "child" and kept.parent_id:
                member = await self._looked(
                    lambda: self._ledger.get_session(kept.parent_id), what="for the member a task agent works for"
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - left as it was known
            logger.warning("whether session %s changes files in a project could not be read", session_id, exc_info=True)
            return
        if (
            kept is None
            or member is None
            or member.kind != "line"
            or not member.project
            or member.project == DEFAULT_PROJECT
        ):
            self._unnote_writer(session_id, guessed=guessed, batch=batch)
            return
        # A run under way has the tools it was opened with, whatever its preset says by now.
        live = self._sessions.get(self._held_by.get(session_id) or "")
        opened = live.changes_files if live is not None and live.session_id == session_id else None
        if opened is not None:
            changes = opened
        else:
            try:
                changes = (await self._template_of(kept)).changes_files
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - not told: held to the rule
                changes = True
        if changes and await self._works_in_tree(member):
            # It changes files in a git worktree of its own, and so does a task agent it
            # started: neither waits for whoever works in the project's directory, nor is
            # waited for there. (Known of where it works, not guessed: taken off at work too.)
            self._unnote_writer(session_id, guessed=True, batch=batch)
            return
        if changes:
            self._writes_in[session_id] = (member.project, member.id)
        else:
            # (Known of the run itself, it is as good as looked at: taken off though it is at work.)
            self._unnote_writer(session_id, guessed=guessed or opened is not None, batch=batch)

    def _unnote_writer(self, session_id: str, *, guessed: bool = False, batch: bool = False) -> None:
        """Take a session off the ones that change files in a project, unless a run of it is under way.

        One at work was opened with the tools its preset had then: a
        template changed since, or a new commission filed for it, does
        not make that run one that reads. It is looked at again with the
        next commission, once this one let go of it. One that was noted
        on a guess (``guessed``: as it became a project's member, before
        it was looked at) is taken off whether at work or not: nothing
        but the guess said it changes files. What waited for it is looked
        at then, unless this is one of several being noted together
        (``batch``): whoever notes them looks once they all are.
        """
        if guessed or self._held_by.get(session_id) is None:
            taken = self._writes_in.pop(session_id, None) is not None
            if taken and not batch and self._queue and not self._closed:
                # One that waited for it may start now, and nothing else may come by to say so.
                self._spawn(self._start_next())

    async def _settle_for_the_queue(self, commission_id: str) -> None:
        """Settle the model of the session of a commission that found no place, before it is queued.

        Settled as it is queued, and not by what the user sets while it
        waits (``settle_model``). A place may come free meanwhile, while it
        is not yet in the queue for whoever gives places to see: the caller
        tries again for one.
        """
        try:
            queued_in = await self._ledger.get_session(self._session_of.get(commission_id))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - queued all the same, and settled when it starts
            logger.warning("the session of commission %s could not be read to settle its model", commission_id)
            return
        if queued_in is not None:
            await self.settle_model(queued_in)

    async def _still_queueable(self, commission_id: str) -> bool:
        """Return whether a commission is still to be queued after a wait: not ended meanwhile. True when unknown."""
        try:
            current = await self._ledger.get(commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - queued, as it would have been
            return True
        return current is not None and current.status not in ENDED_STATUSES

    async def _preset_chosen(self, commission_id: str) -> str | None:
        """Return the preset a task agent was started with by the one that started it; None when that one named none.

        On record with its commission from the moment that was filed
        (``_cb_subagent_start``), and read from there whenever it is given
        its session: also when its start failed before it had one and it
        is taken up again later, or by another host process. A task agent
        that was to read only is not opened as a worker for that.
        """
        for event in await self._ledger.events(commission_id, limit=_PRESET_ON_RECORD_WITHIN):
            if event.type == "preset":
                return str(event.payload.get("preset") or "") or None
        return None

    async def _project_about(self, project: str) -> str:
        """Return what a project is for, as its record says; empty when it says nothing or cannot be read."""
        try:
            found = await self._space.get_project(project)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the session is made all the same, with its first commission's title
            logger.warning("reading what a project is for failed", exc_info=True)
            return ""
        return found.description if found is not None else ""

    async def _opened_to_change_files(self, kept: Session) -> bool:
        """Whether a session can change files by the template it is opened by (``Template.changes_files``); raises as ``_template_of``."""
        return bool((await self._template_of(kept)).changes_files)

    async def _launch(
        self,
        commission_id: str,
        *,
        prompt: str | None = None,
        still_wanted: Callable[[], bool] | None = None,
        on_launch_result: Callable[[bool, bool], Awaitable[None]] | None = None,
    ) -> bool:
        """Start a commission whose place is taken; a place it leaves unused goes to the queue."""
        started = False
        outcome: list[str] = []
        try:
            with call_audit.commission_entry():
                started = await self._start(
                    commission_id, prompt=prompt, still_wanted=still_wanted, outcome=outcome
                )
            if not started:
                await self._start_next()
            return started
        finally:
            if on_launch_result is not None:
                prompt_sent = started or outcome == ["prompted"]
                retryable = (not prompt_sent) and (
                    outcome == ["unwanted"]
                    or (
                        not outcome
                        and (self._closed or (still_wanted is not None and not still_wanted()))
                    )
                )
                try:
                    await asyncio.shield(on_launch_result(prompt_sent, retryable))
                except Exception:  # noqa: BLE001 - finalizer never masks launch outcome
                    logger.warning("launch result callback failed for %s", commission_id, exc_info=True)

    async def _start(
        self,
        commission_id: str,
        *,
        prompt: str | None = None,
        still_wanted: Callable[[], bool] | None = None,
        still_ready: Callable[[], bool] | None = None,
        outcome: list[str] | None = None,
    ) -> bool:
        """Open the session of a commission and give it its work. Returns whether it started.

        The caller has taken the commission's place with ``_take_place``. When
        this returns False the place is given back, at once or, for a session
        that has to be closed again, once it is closed.

        ``still_wanted`` comes with a commission that was over and is taken
        up again (``tell``). A stop of everything ends what is under way,
        and such a commission is not until its status is written here: the
        stop does not find it. So it is asked here, after everything this
        waits for and before the commission is given its work. (It says no
        as well when NekoPower was switched off meanwhile.)
        """
        session = self._sessions.get(commission_id)
        if session is None:
            return False

        def unwanted() -> bool:
            return still_wanted is not None and not still_wanted()

        def paused() -> bool:
            return still_ready is not None and not still_ready()

        def receiving() -> bool:
            return (
                self._sessions.get(commission_id) is session and not session.closing and not unwanted() and not paused()
                and (session.stands is None or session.stands.status not in ENDED_STATUSES)
            )

        async def abandon_unwanted_start() -> None:
            if not await self._restore_unstarted_pr_repair(commission, detach=True):
                await self._ledger.transition(
                    commission.id, "cancelled", reason=_STOPPED_MEANWHILE_REASON,
                    only_from=("queued", "working", "waiting_user"),
                )

        brief_loaded = False
        loaded_space_fp: dict[str, Any] | None = None
        extra_carried: list[str] = []

        async def open_if_authorized(runtime, spec) -> bool:
            nonlocal brief_loaded, loaded_space_fp
            # A preset without memory is told nothing that was noted before:
            # it works with what it is handed. The user's rules it is told
            # like any other; they are no memory, and it may run commands.
            brief, loaded_space_fp = await self._space_brief_with_fingerprint(
                commission, receiving, rules_only=not template.remembers
            )
            if self._closed or self._sessions.get(commission_id) is not session:
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                return False
            if session.closing or (session.stands is not None and session.stands.status in ENDED_STATUSES):
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission_id)
                return False
            if unwanted():
                if outcome is not None:
                    outcome[:] = ["unwanted"]
                await abandon_unwanted_start()
                self._discard(commission_id)
                return False
            if paused():
                moved_back = await self._ledger.transition(commission_id, "queued", reason="deferred while paused")
                if moved_back.applied:
                    await self._leave_cleared(session)
                    requeued = self._requeue_deferred(
                        commission_id,
                        session.session_id,
                        prompt=prompt,
                        still_wanted=still_wanted,
                        still_ready=still_ready,
                        extra_carried=extra_carried,
                    )
                    if not requeued:
                        await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
                    await self._tree_not_started(commission_id)
                else:
                    self._discard(commission_id)
                return False
            if brief is None:
                brief_loaded = False
                loaded_space_fp = None
                spec = spec.model_copy(update={"workspace_brief_unavailable": True, "space_brief_tokens": 0})
            else:
                brief_loaded = True
                if brief:
                    from utils.tokenize import count_tokens

                    if spec.instructions_encoded:
                        from nekopower.runtime.prompt import escape_system_prompt_boundary

                        encoded_brief = escape_system_prompt_boundary(brief)
                        joined = f"{spec.instructions}\n\n{encoded_brief}" if spec.instructions else encoded_brief
                    else:
                        joined = f"{spec.instructions}\n\n{brief}" if spec.instructions else brief
                    brief_tokens = await asyncio.to_thread(count_tokens, brief)
                    if self._closed or self._sessions.get(commission_id) is not session:
                        if outcome is not None and (self._closed or unwanted()):
                            outcome[:] = ["unwanted"]
                        return False
                    if session.closing or (session.stands is not None and session.stands.status in ENDED_STATUSES):
                        if outcome is not None and (self._closed or unwanted()):
                            outcome[:] = ["unwanted"]
                        self._discard(commission_id)
                        return False
                    spec = spec.model_copy(update={"instructions": joined, "space_brief_tokens": brief_tokens})
                else:
                    spec = spec.model_copy(update={"space_brief_tokens": 0})
            await runtime.start(spec)
            session.opened_in_runtime = True
            if kept.model_was and choice.ident:
                # Its row says it is sent to another model than its task agent last ran on (its
                # preset was changed): it has run there once an event shows a run of this start
                # at work (``_note_ran_on``), not by the runtime having taken the command. A
                # start that is refused after this, whose first message is never sent, or whose
                # run fails before its first request, sent nothing of its conversation there.
                session.started_on = choice.ident
            if not told_as and last_as != now_as:
                # Nothing to tell it: what it is opened as is on record from here on, whatever
                # becomes of this start, for the next start to tell a change by; also one made
                # while this start was under way, which read the preset before it. (With
                # something to tell, once the session took the message that says it: a start
                # that is stopped or refused before that tells it with the next one.)
                session.started_as = now_as
                await self._note_started_as(session)
            return True

        # Read where the session's template is, below; "" until then.
        now_as = last_as = told_as = ""
        # The sentence this start was given is the user's from the outset:
        # a failure while it is set up keeps it too.
        session.carried = [prompt] if prompt is not None else []
        carried: list[str] = []
        try:
            held = self._held.get(commission_id)
            if held is not None:
                # Its review is being written down this moment: it goes on
                # once that is done.
                await held.wait()
            clearing = self._clearing.get(session.session_id)
            if clearing is not None:
                # What was said in its session long ago is being removed
                # this moment; the session is opened once that is done.
                await clearing.wait()
            # The host is summing its session up this moment, nothing having
            # been at work in it: that is cut short, and the session is the
            # commission's once the runtime has let go of it.
            if not await self._stop_compacting(session.session_id):
                # The runtime has not said that it closed the session the
                # host had open. Opened for the commission now, what the
                # runtime says of that earlier opening would be taken for
                # the commission's. So the commission fails, with this as
                # its reason, and can be handed in again; the session
                # stays the host's until the runtime has said that it is
                # closed, or is gone.
                raise RuntimeError(_SESSION_NOT_GIVEN_BACK)
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.status not in ("queued", "blocked", "failed", "waiting_user"):
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission_id)
                return False
            if not commission.session_id:
                # On record with no session: the user was asked whether another member is to do it,
                # and it could not be put back among the queued with its session (``_ask_beside``).
                # It is the session's it starts in.
                commission = await self._ledger.update(commission_id, session_id=session.session_id) or commission
            kept = await self._ledger.get_session(session.session_id)
            if kept is None:
                raise RuntimeError("the session of the commission is not on record")
            # The model the session is sent to: settled when it was made
            # (now, where it was not), and read anew.
            choice = await self.session_model(kept)
            config = choice.config
            if not config or not config.get("model"):
                raise RuntimeError("no model is configured for task agents")
            chosen_as = kept.preset
            await self._use_project(commission)
            kept = await self._ledger.get_session(session.session_id)
            if kept is None:
                raise RuntimeError("the session of the commission is not on record")
            if kept.preset != chosen_as:
                # Given another preset since its model was read, and with it the model of that
                # one (``change_duty``): this start opens it as what is on this row, below, and
                # sends it where this row says, not where the preset it had was sent.
                choice = await self.session_model(kept)
                config = choice.config
                if not config or not config.get("model"):
                    raise RuntimeError("no model is configured for task agents")
            session.cleared_before = kept.status == "cleared"
            if session.cleared_before:
                self._bump_session_taint_gen(session.session_id)
                if kept.space_tainted:
                    await self._ledger.update_session(session.session_id, space_tainted=0)
            elif kept.space_tainted:
                self._tainted_sessions.add(session.session_id)
            # What the session may do and is told of its role. One whose
            # preset cannot be used fails here, with the reason.
            template = await self._template_of(kept)
            # What this start opens it as is the preset read here, whatever it is changed to
            # while the start is under way: the runtime is told (``head_of``), and puts the head
            # of its requests together anew where the one it kept was made for another. Where
            # its task agent last knew itself as another (``preset_told``), it is told of the
            # change with the first message (``duty_note`` below), once.
            now_as, last_as = kept.preset, kept.preset_told
            told_as = last_as if last_as and last_as != now_as else ""
            if (
                kept.kind == "fork"
                and kept.forked_from
                and _carried_on(commission)
                and await self._ledger.carried_on_in(kept.id)
            ):
                # A commission of the project carried on in a copy of its
                # session (``_carry_on_in_copy``), also when it is taken
                # up again there, or one that follows it up there; not one
                # filed in a copy made by other means.
                session.carries_on_for = kept.forked_from
            # Where a session is kept and where its task agent works are the
            # session's, on record from when it was first opened. Until then
            # they follow from what its first commission brings: the working
            # directory of its project, or the one it was started with.
            initial_workdir = kept.workdir or commission.workdir
            if (
                not initial_workdir
                and kept.kind == "single"
                and commission.parent_id is None
                and (not (kept.project or commission.project) or (kept.project or commission.project) == DEFAULT_PROJECT)
            ):
                initial_workdir = str(
                    self._paths.ad_hoc_work_dir(
                        commission.id, commission.title, created_at=commission.created_at
                    )
                )
            place = dataclasses.replace(
                kept, workdir=initial_workdir, project=kept.project or commission.project
            )
            from nekopower.runtime.protocol import GatewaySpec

            async def prepare_place(target_place: Any) -> tuple[str, str, str | None] | None:
                def resolve_paths() -> tuple[Any, Any, tuple[str, ...]]:
                    session_dir = self._session_dir_of(target_place)
                    workdir_path = self._workdir_of(target_place, session_dir)
                    return session_dir, workdir_path, self._path_aliases(workdir_path)

                while True:
                    session_dir_path, workdir_path, workdir_aliases = await asyncio.to_thread(resolve_paths)
                    if self._closed or self._sessions.get(commission_id) is not session:
                        return None
                    if not await self._claim_workdir_for_start(
                        commission_id, workdir_path, aliases=workdir_aliases
                    ):
                        continue
                    break

                def _mkdir_and_probe() -> tuple[str, str, str | None]:
                    # In here: where the session is kept, and which runtime holds
                    # what was said in it, is told by what is on the disk.
                    session_dir_path.mkdir(parents=True, exist_ok=True)
                    workdir_path.mkdir(parents=True, exist_ok=True)
                    return str(session_dir_path), str(workdir_path), _task_agents_facade._begun_in(target_place, session_dir_path)

                from utils.asyncio_executor import to_thread_through_cancellation

                return await to_thread_through_cancellation(_mkdir_and_probe)

            prepared = await prepare_place(place)
            if prepared is None:
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._starting_workdirs.pop(commission_id, None)
                return False
            session_path, workdir, begun_in = prepared
            # Where its session works; the commission itself may be worked on
            # in a git worktree of that directory, made now or found again
            # (``tree_work.py``). The session keeps the directory it has on
            # record: the next commission's worktree is made from there.
            home = workdir
            try:
                tree = await self._tree_to_work_in(commission, kept, home, bool(template.changes_files))
            except PullRequestUnderReview:
                self._discard(commission_id)
                return False
            if tree is not None:
                workdir = tree.workdir
                if commission.pr_auto_allowed and commission.parent_id is None and not tree.pr_url:
                    session.pr_repository = tree.pr_repository
            self._session_workdirs[commission_id] = workdir
            # Whether this commission was opened in its session before: the
            # message that says what it is was sent, and taken. And whether
            # it is the one its session is at: a commission that was stuck
            # lets the session go on with the next, and what it is told
            # after that reads as part of that other one.
            # (In this session: one begun in a copy of it and handed back
            # took its opening message there, which this one never saw.)
            opened_at = await self._ledger.opened_in(commission.id, session.session_id)
            opened = opened_at is not None
            at_it = opened and await self._ledger.opened_last(session.session_id) == commission.id

            # A preset that withholds tools is held to in dsh by what its session is told
            # (its role, and that the tools dsh has of its own are not used: ``preset_notes``)
            # and by the tools of the host's it is opened without; the tools dsh has of its
            # own the host cannot keep from it. So such a session is opened wherever any
            # other would be, the leader of a project included (it hands work out by the
            # host's tools, which dsh is served), and one begun in dsh goes on there. Only a
            # session whose preset caps its requests stays with the built-in runtime, where
            # it is not begun in dsh already: the host cannot count requests in dsh.
            builtin_only = template.max_requests is not None and begun_in != RUNTIME_DSH
            if not choice.agent:
                # A model the user set for the preset is used in the
                # built-in runtime only, for now: dsh starts its processes
                # by the task agent model. A session that was begun in dsh
                # goes on there, with that model, as before.
                if begun_in == RUNTIME_DSH:
                    choice = await self.role_models.agent()
                    config = choice.config
                    if not config or not config.get("model"):
                        raise RuntimeError("no model is configured for task agents")
                    # On record as what it is sent to, for whoever reads it.
                    await self._keep_model(kept, choice, True)
                else:
                    builtin_only = True
            from nekopower.host.role_models import is_free_key

            model = await self._model_of(config)
            session.model = (config.get("base_url"), config.get("model"))
            session.free = choice.free
            session.fallback_free = (
                is_free_key(model.fallback_model.api_key) if model.fallback_model is not None else False
            )
            session.fallback_model = (
                model.fallback_model.model if model.fallback_model is not None else None
            )

            runtime_name, runtime, fallback = await self._choose_runtime(
                commission, model, begun_in, builtin_only=builtin_only
            )
            # Uninstall/replace must see this commission before pre-compaction or gateway setup yields.
            session.runtime, session.runtime_name = runtime, runtime_name
            # COMPACT-16: before resuming a long built-in transcript on a new
            # model with a smaller context window, pre-compact once using the
            # previous larger-window model (best-effort, fail-open).
            if runtime_name == RUNTIME_BUILTIN and begun_in == RUNTIME_BUILTIN and not session.cleared_before:
                precompacted = await self._maybe_precompact_for_model_switch(
                    commission,
                    kept,
                    choice,
                    model,
                    workdir=home,
                    session_path=session_path,
                    template=template,
                    still_active=receiving,
                )
                if precompacted:
                    try:
                        refreshed = await self._ledger.get_session(session.session_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - pre-compaction succeeded; fall back to cached session metadata
                        logger.warning(
                            "task agent %s: refreshing session metadata after pre-compaction failed; continuing with prior record",
                            session.session_id,
                            exc_info=True,
                        )
                        refreshed = None
                    if refreshed is not None:
                        kept = dataclasses.replace(
                            kept,
                            compacted_at=refreshed.compacted_at,
                            context_tokens=refreshed.context_tokens,
                        )
            url = await self._gateway.start() if self._gateway is not None else None
            # Freeze the opening in delivery order immediately before its grant.
            # Later messages stay in _notes and are delivered as steering.
            notes = self._notes.pop(commission.id, [])
            carried = self._carried.pop(commission.id, [])
            extra_carried = [*carried, *notes]
            session.carried = [*carried, *session.carried, *notes]
            gateway_spec = None
            if self._gateway is not None:
                from config.nekopower_settings import FIRST_TURN_DEVICE_TOOLS

                groups: tuple[str, ...] = ()
                browser_context = None
                custom_tools = {"tools", "tool_choice"}.intersection(model.extra_body or {})
                if FIRST_TURN_DEVICE_TOOLS and kept.kind != "fork" and not custom_tools:
                    from nekopower.device_intent import classify_device_intent

                    # On relaunch, a short follow-up like "click login" belongs to the
                    # same commission's browser task. A new commission starts afresh.
                    # After this commission's session has been summed up, the
                    # original dispatch is history. A restart or idle wake
                    # must not put a folded device back in the request.
                    summed_up = opened_at is not None and kept.compacted_at is not None and kept.compacted_at >= opened_at
                    follow_up = "\n".join(piece for piece in session.carried if not isinstance(piece, (_Handed, _Unsaid, _Found)))
                    if not summed_up:
                        groups, browser_context = classify_device_intent(
                            commission.dispatch_text + "\n" + follow_up, browser_context=None,
                        )
                    elif follow_up:
                        _, browser_context = classify_device_intent(commission.dispatch_text, browser_context=None)
                        groups, browser_context = classify_device_intent(follow_up, browser_context=browser_context)
                    if groups and runtime_name == RUNTIME_DSH:
                        supports = getattr(runtime, "supports_device_schemas", None)
                        if supports is None or not supports(model):
                            groups = ()
                token = self._gateway.issue(
                    commission.id,
                    candidate_plugin_ids=self._candidates.get(commission.id, ()),
                    supports_images=model.supports_images,
                    # A copy of a session changes nothing, whichever way; nor
                    # does a session whose preset is without the tool that calls.
                    reads_only=kept.kind == "fork" or template.calls_nothing,
                    first_turn_groups=groups,
                    # As the host filed it: a plugin in development is served to its own project alone.
                    project=commission.project,
                )
                gateway_spec = GatewaySpec(
                    url=url, token=token, opening_browser_context=browser_context if groups else None,
                )

            if unwanted():
                # Everything was stopped while this was being set up, and
                # the stop left a commission that was over alone: it stays
                # as it was. What it was to be told goes with the stop.
                if outcome is not None:
                    outcome[:] = ["unwanted"]
                if commission.source == "cron" and commission.status not in ENDED_STATUSES:
                    await abandon_unwanted_start()
                elif commission.status == "queued":
                    # A PR repair has a worktree reservation to give back. Other
                    # commissions keep their status so a newer message can take over.
                    await self._restore_unstarted_pr_repair(commission, detach=True)
                self._notes.pop(commission.id, None)
                self._discard(commission.id)
                await self._tree_not_started(commission.id)
                return False
            if paused():
                requeued = self._requeue_deferred(
                    commission.id,
                    session.session_id,
                    prompt=prompt,
                    still_wanted=still_wanted,
                    still_ready=still_ready,
                    extra_carried=extra_carried,
                )
                if not requeued:
                    await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                await self._tree_not_started(commission.id)
                return False
            moved = await self._ledger.transition(
                commission.id,
                "working",
                reason="a task agent took it up",
                runtime=runtime_name,
                route="task_agent",
                workdir=workdir,
                session_dir=session_path,
            )
            if not moved.applied:
                # Stopped while it was being prepared.
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission.id)
                await self._tree_not_started(commission.id)
                return False
            # (A git worktree it goes on in is at work in from here on, and not before:
            # a start that came to nothing left it as the user was to decide on it.)
            await self._tree_at_work(commission.id, kept.id)
            # Where its session works was read above, and a commission that
            # was stuck or failed is not under way until the line before
            # this one: the user may have changed where the project works in
            # between, which nothing under way kept them from. From here on
            # it is under way and the directory stays (``Ledger.move_project``),
            # so it is read once more: a session that works somewhere else
            # by now starts there, and that is what is put on record, not
            # the directory this start began with.
            again = await self._ledger.get_session(session.session_id)
            if again is not None and again.workdir and again.workdir != kept.workdir:
                kept = again
                place = dataclasses.replace(
                    kept, workdir=kept.workdir, project=kept.project or commission.project
                )
                prepared = await prepare_place(place)
                if prepared is None:
                    self._starting_workdirs.pop(commission_id, None)
                    return False
                session_path, workdir, begun_in = prepared
                home = workdir
                self._session_workdirs[commission_id] = workdir
                commission = await self._ledger.update(commission.id, workdir=workdir) or commission
            # (A session of one commission may have been made a project's member since it
            # was read, by a commission that came for the same matter: ``Ledger.adopt``. This
            # start goes on as it began, whole: its runtime was chosen and its gateway token
            # issued by the preset as it was read, and a start that took the project's preset
            # for its tools alone would be neither. It is as with one that is at work when it
            # is made a member: the project's preset and rules are its own from its next start.
            # Only whose it is on record must not be written over: ``note_project`` below.)
            # A blocked or failed commission must be working again before its
            # opening brief can reserve a call against the new run.
            spec = await self._spec(
                commission, kept, model, workdir=workdir, session_dir=session_path, gateway=gateway_spec,
                template=template, head_of=now_as,
            )
            session.changes_files = not _CHANGING_TOOLS <= set(spec.disabled_tools)
            if session.changes_files and kept.kind == "child" and kept.parent_id and tree is None:
                # One a leader started was looked at when it asked for it
                # (``_leader_starts_readers``); its preset was read anew for
                # these tools, and a template may have changed in between.
                # It is not opened with tools its leader is without: nothing
                # would make it wait for the member that changes files in
                # the project (``_note_writer`` counts it as no member's).
                # (One of the leader's team has a git worktree to change
                # files in, ``start_team``: that one is opened.)
                starter = await self._ledger.get_session(kept.parent_id)
                if starter is not None and starter.kind == "project":
                    from config.prompts.prompts_nekopower_brain import LEADER_AGENT_CHANGES_FILES

                    raise RuntimeError(LEADER_AGENT_CHANGES_FILES)
            # Noted by the tools it is opened with: its preset was read anew for them, and may
            # say otherwise than when its session was looked at before (a template changed in
            # between). Others of its project wait for it from here on, or wait for it no more.
            await self._note_writer(session.session_id)
            # On record with the session from here on: a later commission of
            # it is opened in the same place. (That the session is at work
            # was written with the commission's status.)
            await self._ledger.update_session(
                session.session_id,
                runtime=runtime_name,
                # (Where the session works, not the worktree this commission has.)
                workdir=home,
                session_dir=session_path,
            )
            # Its project where it has none on record yet, and not over one it was made a
            # member of while this start was under way (what was read above is from before).
            await self._ledger.note_project(session.session_id, place.project)
            if fallback is not None:
                # It was to run in dsh and runs in the built-in runtime instead.
                await self._ledger.append_event(
                    commission.id, "runtime_fallback", {"wanted": RUNTIME_DSH, "runtime": runtime_name, "reason": fallback}
                )
            # What the commission is: said once, in the session it is worked
            # on in, and again only where that is not there to be read, or
            # where the session has been at another commission since.
            # In three wordings, of which one is used: for a session whose
            # conversation is there to be read in the runtime that takes the
            # commission, for one that has none there (never begun, removed
            # since, or in the other runtime), and for the first of these
            # when the session was at another commission since.
            def opens_in(runtime_name: str) -> bool:
                # The commission is opened when it starts, and again when it
                # is taken up where its opening message is not: it never
                # reached the session (the start failed before the session
                # took it), or what was said is in the other runtime (began
                # in dsh, dsh is gone or would not take it), or nowhere any
                # more (removed, being old). Also when its session took the
                # opening message of another commission since: the session
                # is told which commission it is back at, and the runtime
                # keeps this message, not the other one's, through a summary.
                # Otherwise it goes on from what the session holds, with
                # what it is told now.
                return prompt is None or not opened or begun_in != runtime_name or not at_it

            # Authorize space_brief and open the runtime session BEFORE preparing
            # space update notices or overflow prefetches so a denied or
            # unavailable brief can never leak space entries into the opening.
            if not await open_if_authorized(runtime, spec):
                return False
            if runtime_name == RUNTIME_DSH and session.session_id not in runtime.session_ids:
                # dsh was made ready and still opened no session. It says
                # why in an event, which is on its way and is where the
                # reason is recorded (``_on_error``). dsh does not hold the
                # commission, so the built-in runtime takes it here and now,
                # as when dsh could not be made ready (starting over, should
                # dsh have a session of it from before): the user is not
                # left with a failed commission to hand in again.
                session.dsh_refused = True
                session.opened_in_runtime = False
                runtime_name, runtime = RUNTIME_BUILTIN, self._runtimes.builtin()
                session.runtime, session.runtime_name = runtime, runtime_name
                await self._ledger.update(commission.id, runtime=runtime_name)
                await self._ledger.update_session(session.session_id, runtime=runtime_name)
                if not await open_if_authorized(runtime, spec):
                    return False
            if runtime_name == RUNTIME_DSH and begun_in == RUNTIME_DSH and not runtime.resumed(session.session_id):
                # dsh is noted to have the session, and could not take it up
                # (its log is gone, say): it began a new one, in which
                # nothing was said. So the commission is opened there as in
                # a session that holds nothing, with what it is and, when
                # it follows another up, what came of that one.
                begun_in = None

            # With each of them, what the repository it works in keeps for
            # agents: looked for once, where the session works. Not looked
            # for when the commission is not opened in this runtime.
            opens_now = opens_in(runtime_name)
            documents = "" if not opens_now else await self._repository_documents(workdir, session_path)
            if session.cleared_before:
                self._prefetched_by_session.pop(session.session_id, None)
                self._snapshot_overflow_by_session.pop(session.session_id, None)
            reused_snapshot = (
                begun_in == runtime_name
                and not session.cleared_before
                and not (now_as and last_as and now_as != last_as)
            )
            if brief_loaded:
                if reused_snapshot:
                    if not opens_now:
                        space_updates, space_fp = "", None
                    else:
                        space_updates, updates_fp = await self._space_updates_notice(
                            commission, kept, rules_only=not template.remembers, reused=True
                        )
                        # Only advance marks when the update notice read succeeded;
                        # on transient read failure, keep prior marks so the next
                        # reused turn still delivers the notice once readable.
                        space_fp = updates_fp
                    overflow_for_prefetch = self._snapshot_overflow_by_session.get(session.session_id)
                else:
                    space_updates, space_fp = "", loaded_space_fp
                    overflow_for_prefetch = (
                        loaded_space_fp.get("overflowed_by_scope")
                        if isinstance(loaded_space_fp, dict)
                        else None
                    )
                    if isinstance(overflow_for_prefetch, dict):
                        self._snapshot_overflow_by_session[session.session_id] = overflow_for_prefetch
                    else:
                        self._snapshot_overflow_by_session.pop(session.session_id, None)
                space_prefetch, prefetched_keys = (
                    ("", [])
                    if not opens_now
                    else await self._space_prefetch(
                        commission,
                        session.session_id,
                        remembers=bool(template.remembers),
                        overflowed_by_scope=overflow_for_prefetch,
                    )
                )
            else:
                space_updates, space_fp = "", None
                space_prefetch, prefetched_keys = "", []
            # Once, for whichever wording is said: what it says of copies of
            # the session is what is put on record as told (``_note_opened``).
            try:
                copies = await self._copies_said(commission)
            except Exception:  # noqa: BLE001 - it starts all the same; what copies did is told with the next
                logger.warning("reading what copies of a session finished failed", exc_info=True)
                self._forks_said.pop(commission.id, None)
                self._handed_said.pop(commission.id, None)
                copies = ""

            # Once as well: the sessions that may bear on a commission taken as new work, and
            # what a member that changes no files is told of a commission that needs a change.
            related = await self._related_said(commission, kept)
            role_note = self._changes_nothing_said(commission, kept, template)

            async def worded(*, cleared: bool, back: bool = False, excerpt: str = "", past: str = "") -> str:
                return await self._opening(
                    commission,
                    cleared=cleared,
                    back=back,
                    excerpt=excerpt,
                    past=past,
                    documents=documents,
                    copies=copies,
                    space_updates="" if cleared else space_updates,
                    space_prefetch=space_prefetch,
                    related=related,
                    role_note=role_note,
                    pr_available=bool(session.pr_repository),
                )

            # A session that holds nothing in the runtime that takes the
            # commission (the second wording) is told, besides, what she
            # and the user said just before it: a session with something
            # in it has that to tell what the commission refers to.
            excerpt_as_of = self._times_dropped(commission)
            excerpt = self._excerpt(commission)
            # And, where its task agent did something before, who it is: a session that
            # holds nothing may be one it was recalled into, or one whose record was removed.
            # (Not one whose preset has it start from nothing it noted before, ``memory: none``:
            # what it did before would colour what it is to judge afresh.)
            past = await self._past_said(commission, kept) if template.remembers else ""
            # And of the members that were merged into it since it last started, once.
            took_over = await self._took_over_said(commission, kept)
            onward = await worded(cleared=False)
            anew = (
                await worded(cleared=True, excerpt=excerpt, past=past)
                if commission.continues or excerpt or past or space_updates
                else onward
            )
            back_at_it = await worded(cleared=False, back=True) if opened and not at_it else onward

            def first_message(runtime_name: str) -> tuple[list[str], bool]:
                here = begun_in == runtime_name
                opens = opens_in(runtime_name)
                # Which runtime it is decides the wording, as it decides
                # whether it is said: a commission that follows another up
                # in a session that began in dsh and is taken by the
                # built-in runtime finds nothing "above", and is told what
                # came of the other instead.
                said = anew if not here else back_at_it if opened else onward
                parts = [
                    *preset_notes(
                        told_as, now_as, template, in_dsh=runtime_name == RUNTIME_DSH,
                        # Whether what was said under the other preset is in the conversation
                        # that takes this message (not removed since, nor in the other runtime).
                        above=here and not session.cleared_before, opens=opens,
                    ),
                    *(took_over if opens else []),
                    *([said] if opens else []), *carried,
                    *([prompt] if prompt is not None else []),
                ]
                # Keep answer envelopes intact until the runtime is ready to receive them.
                return [*parts, *notes], opens

            text, opens = first_message(runtime_name)
            self._note_merged_said(commission.id, opens)
            if opens and (commission.pr_delivery_requested or commission.pr_auto_allowed) and commission.continues:
                await self._inherit_pr_followup_taint(commission.id, session.session_id, commission.continues)

            async def stopped_meanwhile() -> bool:
                current = await self._ledger.get(commission.id)
                if self._closed or self._sessions.get(commission.id) is not session or current is None or current.status != "working":
                    if outcome is not None and (self._closed or unwanted()):
                        outcome[:] = ["unwanted"]
                    return True
                if unwanted():
                    # Everything was stopped while its status was being
                    # written: the stop looked at a commission that was
                    # over, and this one is at work with nothing to end it.
                    # It is stopped here, as it would have been there.
                    if outcome is not None:
                        outcome[:] = ["unwanted"]
                    await abandon_unwanted_start()
                    return True
                if paused():
                    moved_back = await self._ledger.transition(commission.id, "queued", reason="deferred while paused")
                    if moved_back.applied:
                        requeued = self._requeue_deferred(
                            commission.id,
                            session.session_id,
                            prompt=prompt,
                            still_wanted=still_wanted,
                            still_ready=still_ready,
                            extra_carried=extra_carried,
                            keep_session_open=True,
                        )
                        if not requeued:
                            await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                    return True
                return False

            # Starting can take a while (the runtime process coming up). A stop
            # meanwhile found no session to close; this one must get no work.
            # The first request is paid for after that and before the prompt
            # that makes it: with the quota used up, a task agent sends
            # nothing at all, and a start that fails or is stopped costs
            # nothing. (Later requests are counted as their usage is reported.)
            # Counting takes a moment too, so a stop is looked for again; a
            # stop that lands then has paid for a request it does not make.
            if await stopped_meanwhile():
                await self._close_session(session)
                return False
            if not await self._pay_first_request(session):
                if outcome is not None:
                    outcome[:] = ["failed"]
                # What the user added before and while it was being set up
                # stays for when it is taken up again, as it did when this
                # failed before anything was started. The session keeps its
                # place until its own close comes back, as every other close
                # does: a new session of the same commission started before
                # that would be released by it.
                self._keep_unsent(session)
                # Taken up again after it was at work on it before (its quota
                # ran out then, say): part of it may be done, and what she is
                # told, and keeps, must not say it never started.
                await self._fail(
                    commission.id,
                    _QUOTA_RUN_REASON if opened else _QUOTA_REASON,
                    said="quota_run" if opened else "quota",
                )
                await self._close_session(session)
                # What was passed on while the failure was being written.
                self._keep_unsent(session)
                return False
            # The wake requests whose text this first message brings: what
            # was handed to the commission while it had no session open (it
            # rested, or was being started), and, for one that was filed for
            # notes and is told what it is, those notes. (Read before the
            # last look at whether it was stopped: reading waits.)
            riding = [wake for piece in session.carried for wake in getattr(piece, "wakes", ())]
            if opens and commission.source == "session":
                riding = [*riding, *await self._ledger.opening_wakes(commission.id)]
            has_answers = any(isinstance(piece, _Unsaid) for piece in session.carried)
            for attempt in range(2):
                run = self._permissions.current_run(commission.id) if has_answers else None
                async with self._answer_delivery(session, session.carried) as render:
                    while True:
                        if await stopped_meanwhile():
                            # The stop has closed the session already.
                            await self._close_session(session)
                            return False
                        if not excerpt or self._times_dropped(commission) == excerpt_as_of:
                            # (Nothing is awaited between this and the message
                            # being sent: it is not stopped, and the session is
                            # still its own, when it is.)
                            break
                        # What is kept of the main dialogue was dropped while the
                        # session was being set up, which takes a while (NekoPower
                        # went off; it may be on again by now). What was said
                        # before that is not handed over after it: the opening
                        # message is made again, without it. Making it waits for
                        # something, so whether the commission was stopped, and
                        # whether more was dropped, is looked at once more.
                        excerpt_as_of = self._times_dropped(commission)
                        excerpt = self._excerpt(commission)
                        anew = (
                            await worded(cleared=True, excerpt=excerpt, past=past)
                            if commission.continues or excerpt or past or space_updates
                            else onward
                        )
                        text, opens = first_message(runtime_name)
                        self._note_merged_said(commission.id, opens)
                    # Whether a person's words are in it: what she dispatched or the
                    # user said, told to the session for the first time (the message
                    # that tells a commission what it is, unless it was filed for
                    # notes), or something kept to be said. Not where it is only
                    # what wake requests brought; nor is it for the message that
                    # says once more what the commission is, to a session that was
                    # at another one since or holds nothing of it: nobody spoke now.
                    # (A question another session asked, which a copy answers, is
                    # what a model wrote.)
                    if run is not None and not run() and attempt == 0:
                        # A peer message ended the receiving run while we checked.
                        # Close its pending row and borrow as the current run once.
                        continue
                    said_first = opens and not opened and commission.source not in ("session", "ask", "cron")
                    nobody = not said_first and all(
                        isinstance(piece, (_Handed, _Unsaid, _Found, _NonHumanNote)) for piece in session.carried
                    )
                    next_input = session.sent + 1
                    if told_as:
                        # On record as started under this preset once the session took the
                        # message, which tells it of the change (``_note_opened``).
                        session.started_as, session.started_as_with = now_as, next_input
                    # Stage brief marks and prefetched keys against the prompt input number
                    # so they commit only after the runtime accepts the message (and are
                    # discarded if the runtime refuses it via error(command="prompt")).
                    if space_fp is not None and brief_loaded and (opens or not reused_snapshot):
                        self._pending_space_fp[commission.id] = (next_input, space_fp)
                    if opens and prefetched_keys:
                        self._pending_prefetched[commission.id] = (next_input, list(prefetched_keys))
                    if any(isinstance(piece, self._TaintedNote) for piece in session.carried):
                        self._pending_input_taint.setdefault(commission.id, {})[next_input] = session.session_id
                    repair = self._pr_repair_starts.get(commission.id)
                    if repair is not None and repair.head_to_record:
                        session.pr_repair = repair
                        session.pr_repair_input = next_input
                    # (Not sent, the start fails and nothing of it is taken: it is told with the next.)
                    await self._send_text(runtime, session, "prompt", render(text), opening=opens, wakes=riding, human=not nobody)
                    if repair is not None:
                        repair.prompt_sent = True
                    if outcome is not None:
                        outcome[:] = ["prompted"]
                break
            session.ready = True
            # What was passed on while the session was being set up. Like the
            # prompt, it is the user's until the run is seen at work.
            for note in self._notes.pop(commission.id, []):
                session.carried.append(note)
                note_human = not isinstance(note, (_Handed, _Unsaid, _Found, _NonHumanNote, self._TaintedNote))
                if not await self._send_text(runtime, session, "steer", note, human=note_human):
                    await self._wake_working(
                        commission.id,
                        note,
                        reason="its idle session was closed; a queued note takes it up again",
                        human=note_human,
                    )
            return True
        except asyncio.CancelledError:
            if outcome is not None and outcome != ["prompted"] and (self._closed or unwanted()):
                outcome[:] = ["unwanted"]
            if not self._closed and self._close_unstarted(session):
                # Its session is open in a runtime: the place goes to the
                # queue when its close comes back.
                raise
            if commission_id in self._deferred_queued and commission_id in self._queue:
                self._queue.remove(commission_id)
                self._resume.pop(commission_id, None)
                self._deferred_queued.discard(commission_id)
            self._discard(commission_id)
            if not self._closed:
                # Whoever started it was cancelled; the queue still gets the place.
                self._spawn(self._start_next())
            else:
                # Shutting down gave up on this start, possibly after it was
                # recorded as working: with its session gone, the commission
                # ends here rather than be left working for nobody.
                await asyncio.shield(
                    self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
                )
            raise
        except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
            if outcome is not None and outcome != ["prompted"]:
                outcome[:] = ["failed"]
            logger.warning("starting a task agent for %s failed: %s", commission_id, exc)
            if commission_id in self._deferred_queued and commission_id in self._queue:
                if self._close_unstarted(session):
                    # Runtime close failed transiently for a paused deferred
                    # commission: retry close in background and keep its queue
                    # entry and readiness/wanted predicates intact until release.
                    return False
                # Unrecoverable close failure: remove from the queue before
                # discarding predicates so a paused commission can never start
                # without its readiness/wanted gates.
                self._queue.remove(commission_id)
                self._resume.pop(commission_id, None)
                self._deferred_queued.discard(commission_id)
            # Noted as a start that failed in its session before what it was to bring is put
            # back to wait (``_keep_unsent``), with nothing awaited in between: a commission
            # filed for that at once would find no pause to wait out. (Not where its work went
            # through and what came after it was refused: see ``said`` below.)
            noted = self._start_failed(session.session_id, session.stops_seen) if not session.sent else None
            # Kept before the session is let go: the user's next words may
            # take the commission up again while the failure is written.
            self._keep_unsent(session)
            if not self._close_unstarted(session):
                # Before the place is given back, which has the hold on the
                # session looked at, and its status written.
                await self._leave_cleared(session)
                self._discard(commission_id)
            # Its work may have gone through before what came after it was
            # refused (what was passed on meanwhile): then it was at work.
            said = "run" if session.sent else "start"
            await self._fail(
                commission_id, f"the task agent could not be started: {exc}", said=said, detail=str(exc), free=session.free,
                start_noted=noted,
            )
            # A git worktree this start took as its commission's is let go of (one that was
            # stuck before ends as it was, which nothing else acts on): the user decides on it.
            await self._tree_not_started(commission_id)
            self._keep_unsent(session)
            return False

    async def _model_of(self, config: dict[str, Any], *, resolve_fallback: bool = True) -> Any:
        """Return the ``ModelConfig`` a session is opened with, from the model as it is configured.

        With what is remembered of the model where the configuration does
        not say: whether it sees pictures, the window its sessions are
        managed for, and the length from which a conversation is summed up.
        When ``TASK_AGENT_FALLBACK_MODEL_SLOT`` (or ``NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT``)
        is explicitly enabled and resolves to a distinct model, attaches it as
        ``fallback_model`` without ever blocking primary construction.
        """
        from nekopower.host.role_models import configured_fallback_model_slot
        from nekopower.runtime import ModelConfig

        if "supports_images" not in config:
            config = {**config, "supports_images": await self._sees_images(config)}
        if "context_window" not in config:
            config = {**config, "context_window": await self._context_window(config)}
        if "compact_at" not in config:
            config = {**config, "compact_at": await self._compact_at(config)}
        if isinstance(config.get("fallback_model"), dict):
            nested = await self._model_of(config["fallback_model"], resolve_fallback=False)
            config = {**config, "fallback_model": nested}
        elif resolve_fallback and config.get("fallback_model") is None:
            fallback_target = configured_fallback_model_slot()
            if fallback_target:
                role_models = getattr(self, "role_models", None)
                if role_models is not None:
                    fb_raw = await role_models.resolve_fallback(fallback_target, primary=config)
                    if fb_raw is not None:
                        try:
                            fb_model = await self._model_of(fb_raw, resolve_fallback=False)
                        except Exception:  # noqa: BLE001 - fallback config must never break primary model construction
                            logger.debug("building fallback ModelConfig failed; continuing without fallback", exc_info=True)
                        else:
                            config = {**config, "fallback_model": fb_model}
        return ModelConfig(**config)

    async def model_cache_supported(self, model: Any) -> bool:
        """Whether prompt caching has been seen working for ``model`` (a ``ModelConfig``), for ``TaskAgentSpec.cache_supported``.

        False when nothing is known, and when looking it up fails: it is a hint
        to the session and must not keep one from opening.
        """
        if self._model_capabilities is None or not getattr(model, "model", None):
            return False
        try:
            ttl_info = await self._model_capabilities.cache_ttl_info(
                getattr(model, "base_url", None),
                model.model,
                dialect=getattr(model, "api_protocol", None),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - optional hint must not block opening
            return False
        return ttl_info.get("cache_supported") is True

    async def _spec(
        self, commission: Commission, kept: Session, model: Any, *, workdir: str, session_dir: str, gateway: Any,
        idle_compaction: bool = False, template: Any = None, head_of: str = "",
    ) -> Any:
        """Return what a runtime is given to open a session with, for the commission that is worked on in it.

        ``template`` is the preset the session is opened by (``_template_of``;
        looked up here when it is not given): the tools it withholds are
        withheld besides those below, its sessions make no more requests
        in one run than it allows, and what it says of the role is in the
        instructions. ``head_of`` is the preset this start opens it as:
        where the system prompt and the tool definitions the runtime kept
        were put together for another, it puts them together anew. Left
        out for a copy, which is opened with what it was copied with.

        ``kept`` is the session as the ledger has it. One that was made
        from another by copying what was said in it is opened without the
        tools that write files, run commands and call capabilities
        (``TASK_AGENT_FORK_WITHHELD_TOOLS``): it has the working directory
        of the session it was copied from, and a working directory is
        written by one session at a time. Its token for the gateway
        calls nothing either (``_start``).
        """
        from config.nekopower_settings import SESSION_ASK_MAX_REQUESTS, TASK_AGENT_FORK_WITHHELD_TOOLS
        from nekopower.runtime import TaskAgentSpec
        from nekopower.runtime.protocol import RuntimeLimits

        image_retention: dict[str, int] = {}
        image_pools: dict[str, str] = {}
        if self._gateway is not None:
            # For every built-in tool that hands pictures back, whether it
            # can be called right now or not: every one of them is reached
            # through the gateway's call tool, one that is switched on while
            # the task agent works included, and its screenshots are
            # limited too.
            image_retention, image_pools = self._image_retention(self._registry.builtins())
        image_evict_at = self._image_evict_at(image_retention)
        # A task agent started by a task agent starts none itself, and
        # neither writes to sessions outside its team nor asks to be woken
        # (``_CHILD_DISABLED_TOOLS``).
        withheld = set(_CHILD_DISABLED_TOOLS) if commission.parent_id is not None else set()
        if kept.kind == "fork":
            withheld.update(TASK_AGENT_FORK_WITHHELD_TOOLS)
        if template is None:
            template = await self._template_of(kept)
        withheld.update(template.withheld())
        task_board_path: str | None = None
        task_owner: str | None = None
        if commission.parent_id is not None:
            chosen = await self._chosen(commission.id)
            raw_board = chosen.get("task_board_path")
            if isinstance(raw_board, str) and raw_board.strip():
                task_board_path = raw_board.strip()
                task_owner = commission.name or kept.name
                if template.read_only:
                    withheld.update(("task_create", "task_update"))
        elif kept.kind == "project":
            # A project leader shares <leader_dir>/tasks.json with teammates started via
            # start_team (tree_work.py). Open the leader's board in shared mode whenever
            # any active child still targets it so neither reconcile_board_epoch() nor
            # _leave_behind() wipes live teammate tasks (top_level=True keeps full leader authority).
            from nekopower.runtime.tools.tasks import TASKS_FILENAME

            leader_board = os.path.join(session_dir, TASKS_FILENAME)
            if await self._leader_has_active_team(commission.id, leader_board):
                task_board_path = leader_board
        if kept.kind != "project":
            # Only the leader of a project hands a commission over, or starts a team for one.
            withheld.update(("hand_over", "start_team"))
        # A copy that answers a question makes no more requests than this,
        # and no session more than its preset allows. Dialogue forks use the
        # tighter ``dialogue_ask_max_requests`` ceiling (default 3).
        ask_cap = SESSION_ASK_MAX_REQUESTS
        if commission.source == "ask":
            dialogue_cap = self._ask_dialogue_fork_max_requests.get(commission.id)
            if dialogue_cap is None and commission.ask_max_requests is not None:
                dialogue_cap = int(commission.ask_max_requests)
            if dialogue_cap is None and kept.kind == "fork" and kept.forked_from:
                fork_src = await self._ledger.get_session(kept.forked_from)
                if fork_src is not None and fork_src.kind == "dialogue":
                    from config.nekopower_settings import MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS

                    dialogue_cap = int(MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS)
            if dialogue_cap is not None:
                ask_cap = max(1, int(dialogue_cap))
        most = [ask_cap] if commission.source == "ask" else []
        if template.max_requests is not None:
            most.append(template.max_requests)
        limits = RuntimeLimits(max_turns=min(most)) if most else RuntimeLimits()
        roster = await self._roster(commission, kept, template)
        instructions = self._base_instructions(
            commission, with_gateway=gateway is not None, template=template, roster=roster
        )
        space_root: str | None = None
        if self._space is not None:
            try:
                space_root = str(self._paths.space().root)
            except Exception:  # noqa: BLE001 - optional hint must not block opening
                space_root = None
        cache_supported = await self.model_cache_supported(model)
        return TaskAgentSpec(
            session_id=kept.id,
            workdir=workdir,
            session_dir=session_dir,
            model=model,
            instructions=instructions,
            instructions_encoded=bool(instructions),
            idle_compaction=idle_compaction,
            head_of="" if kept.kind == "fork" else head_of,
            top_level=commission.parent_id is None,
            disabled_tools=sorted(withheld),
            image_retention=image_retention,
            image_pools=image_pools,
            image_evict_at=image_evict_at,
            gateway=gateway,
            limits=limits,
            task_board_path=task_board_path,
            task_owner=task_owner,
            space_root=space_root,
            cache_supported=cache_supported,
        )

    async def _leader_has_active_team(self, commission_id: str, leader_board_path: str) -> bool:
        """Return whether any active child task agent (including resumable ``blocked`` children) shares ``leader_board_path``."""
        target = os.path.normcase(os.path.abspath(leader_board_path))
        try:
            # ACTIVE_STATUSES includes queued/working/waiting_user plus resumable blocked
            # teammates (e.g. awaiting worktree resolution), while excluding terminal
            # done/failed/cancelled children so historical ended teams never block future resets.
            active = await self._ledger.select(statuses=ACTIVE_STATUSES)
            for item in active:
                if item.parent_id is None:
                    continue
                chosen = await self._chosen(item.id)
                raw_board = chosen.get("task_board_path")
                if isinstance(raw_board, str) and raw_board.strip():
                    if os.path.normcase(os.path.abspath(raw_board.strip())) == target:
                        return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail safe to shared mode rather than risking wiping teammate tasks
            logger.warning(
                "checking active team members for leader commission %s failed; keeping shared board mode",
                commission_id,
                exc_info=True,
            )
            return True
        return False

    async def _leave_cleared(self, session: _Session) -> None:
        """Write a session down as cleared again after a start that failed before a runtime had it open.

        What was said in it had been removed, being old. The commission
        was set working on the way, which says of the session that it is
        at work; when the hold on it is let go it would be written down as
        closed, as one with a conversation in it. No runtime opened it:
        nothing is in it still.
        """
        if not session.cleared_before or session.opened_in_runtime:
            return
        try:
            await self._ledger.update_session(session.session_id, status="cleared")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the status is for showing; the start has failed as it is
            logger.warning("noting that a session is still cleared failed", exc_info=True)

    def _close_unstarted(self, session: _Session) -> bool:
        """Close the runtime session of a start that failed after a runtime had opened it. False when none had.

        Such a start is not over when it fails: the session is still open
        in the runtime, without its work. Discarded as one that was never
        opened, its place and the session it holds would be free while the
        runtime still has it, and the next commission of the session would
        be started into a session that is there already. Closed instead, it
        keeps both until its close comes back, as every session does.
        """
        runtime = self._runtime_of(session)
        if not session.opened_in_runtime or runtime is None or session.closing:
            return False
        session.closing = True

        async def close() -> None:
            try:
                await runtime.close(session.session_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a runtime that cannot close it no longer has it
                logger.warning("closing the session of a start that failed did not work", exc_info=True)
                if self._sessions.get(session.commission_id) is session:
                    if session.commission_id in self._deferred_queued and session.commission_id in self._queue:
                        await self._release(session.commission_id)
                    else:
                        self._discard(session.commission_id)
                        self._spawn(self._start_next())

        self._spawn(close())
        return True

    async def _sees_images(self, config: dict[str, Any]) -> bool:
        """Return whether the task agent model is sent pictures; see ``model_capabilities.py``."""
        if self._model_capabilities is None:
            return True
        try:
            return bool(await self._model_capabilities.sees_images(config.get("base_url"), config.get("model")))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as not having learned otherwise
            logger.warning("looking up what the task agent model can see failed", exc_info=True)
            return True

    async def _context_window(self, config: dict[str, Any]) -> int:
        """Return the window a session with the task agent model is managed for; see ``model_capabilities.py``.

        What the user set for the model, else the setting; and no more than
        the model's provider said it takes, when that was learned.
        """
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW

        if self._model_capabilities is None:
            return TASK_AGENT_CONTEXT_WINDOW
        try:
            return int(await self._model_capabilities.context_window(config.get("base_url"), config.get("model")))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as nothing set and nothing learned
            logger.warning("looking up the window of the task agent model failed", exc_info=True)
            return TASK_AGENT_CONTEXT_WINDOW

    async def _compact_at(self, config: dict[str, Any]) -> int | None:
        """Return the length from which a session with the task agent model is summed up; see ``model_capabilities.py``.

        None leaves it to the runtime, which takes the same part of the
        window as the presets are of each other.
        """
        if self._model_capabilities is None:
            return None
        try:
            # Of the window this session is started with, which the model's
            # configuration may have named itself.
            window = config.get("context_window")
            return int(
                await self._model_capabilities.compact_at(
                    config.get("base_url"), config.get("model"), window=int(window) if window else None
                )
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as nothing set
            logger.warning("looking up where a conversation with the task agent model is summed up failed", exc_info=True)
            return None

    @staticmethod
    def _image_retention(capabilities: list[Any]) -> tuple[dict[str, int], dict[str, str]]:
        """Return how many screenshots of the built-in tools stay in a task agent's context.

        Every tool that needs a model that sees pictures hands screenshots
        back. The first value gives the number for each such tool; the second
        puts them all in one pool, so the number is the most that stay in
        the context at all, whichever tools they came from: what one
        screenshot may weigh is set for that many (``SCREENSHOT_MAX_BYTES``).
        """
        from config.nekopower_settings import TASK_AGENT_SCREENSHOTS_KEPT
        from nekopower.host.gateway import CALL_TOOL

        retention: dict[str, int] = {}
        for capability in capabilities:
            if capability.needs_images and capability.group:
                retention[capability.tool_name] = TASK_AGENT_SCREENSHOTS_KEPT
        if retention:
            # A task agent calls these tools by name through the gateway's
            # own call tool (they are loaded a group at a time and never
            # listed), so their screenshots come back as results of that
            # tool: counted along. Their own names stay in, for a runtime
            # that calls the gateway by them.
            retention[CALL_TOOL] = TASK_AGENT_SCREENSHOTS_KEPT
        return retention, {name: SCREENSHOT_POOL for name in retention}

    @staticmethod
    def _image_evict_at(retention: dict[str, int]) -> dict[str, int]:
        """Return hysteresis eviction trigger counts for each retained image tool.

        When ``keep >= 2`` (default 3), older images stay byte-for-byte intact
        until the pool reaches ``TASK_AGENT_SCREENSHOTS_EVICT_AT`` (default 7),
        preserving KV prompt cache across intermediate steps before batch
        evicting down to ``keep``. When ``keep <= 1``, evict immediately on the
        next image so strict single-image configs keep their exact cap.
        """
        from config.nekopower_settings import TASK_AGENT_SCREENSHOTS_EVICT_AT

        return {
            name: max(keep + 1, TASK_AGENT_SCREENSHOTS_EVICT_AT) if keep >= 2 else keep + 1
            for name, keep in retention.items()
        }

    @asynccontextmanager
    async def _answer_delivery(self, session: _Session, parts: list[str]):
        """Reserve at the receiving commission; render only at the final synchronous handoff."""
        if not any(isinstance(part, _Unsaid) for part in parts):
            yield "\n\n".join
            return

        unavailable = "the session answer could not be authorized for delivery"

        def withheld(texts: list[str], notice: str = DENIED_BY_SETTINGS) -> str:
            return "\n\n".join(notice if isinstance(part, _Unsaid) else part for part in texts)

        owner = session.commission_id
        live = self._permissions.current_run(owner)
        has_dialogue_answer = any(
            isinstance(part, _Unsaid) and getattr(part, "from_dialogue", False) for part in parts
        )
        owner_comm_db: Any = None
        owner_space_tainted = False
        # The persisted taint is read once, AFTER the permission check below (it may wait on an approval
        # prompt), so the final synchronous handoff sees the state as of the last await.
        async with AsyncExitStack() as stack:
            # The answer was produced elsewhere. Its delivery belongs to the recipient.
            stack.enter_context(call_audit.commission_entry())
            record = None
            try:
                record = await call_audit.start_call(self._ledger, owner, "session_action", "receive_answer")
                record.status = "cancelled"
                record.scope_ref = session.session_id

                async def settle_unsubmitted():
                    if record.status != "running":
                        await call_audit.finish_call(record, record.status)

                stack.push_async_callback(settle_unsubmitted)
                decision = await self._permissions.check(
                    owner, "outside_read", scope=SessionActionScope("host:session", "receive_answer", owner), hold_once=True,
                )
            except Exception as exc:  # Fail closed without stopping the recipient's other work.
                if record is not None:
                    record.status, record.reason = "failed", "delivery_unavailable"
                logger.warning("could not register answer delivery (%s)", type(exc).__name__)
                yield lambda texts, **_: withheld(texts, unavailable)
                return
            grant = decision.grant_id
            stack.callback(self._permissions.release_grant, grant)
            record.grant_id = self._permissions.authorization_ref(grant)
            if has_dialogue_answer:
                # The permission check above may have waited a long time (approval prompts): the ledger can
                # have marked the recipient's session tainted meanwhile without touching the in-memory sets,
                # so read the persisted taint again now, after the last await before the synchronous handoff.
                try:
                    owner_comm_db = await self._ledger.get(owner)
                    owner_space_tainted = bool(await self._ledger.commission_is_space_tainted(owner))
                except Exception as exc:  # noqa: BLE001 - fail closed if live taint status cannot be verified
                    logger.warning(
                        "could not re-verify live taint after permission check (%s)", type(exc).__name__
                    )
                    owner_space_tainted = True
            def render(texts: list[str], *, steer: bool = False) -> str:
                if not live():
                    return withheld(texts, unavailable)  # The unsubmitted receipt stays cancelled.
                has_tainted = any(isinstance(part, _Unsaid) and getattr(part, "tainted", False) for part in texts)
                dialogue_in_texts = any(
                    isinstance(part, _Unsaid) and getattr(part, "from_dialogue", False) for part in texts
                )
                recipient_tainted = False
                if dialogue_in_texts:
                    # Re-check live taint synchronously right at final handoff so external
                    # tool returns arriving after fork launch block private dialogue answers.
                    if (
                        owner_space_tainted
                        or owner in self._tainted_commissions
                        or session.session_id in self._tainted_sessions
                        or bool(self._pending_input_taint.get(owner))
                        or has_tainted
                    ):
                        recipient_tainted = True
                    elif owner_comm_db is not None and (
                        str(getattr(owner_comm_db, "origin_trust_tier", "T0") or "T0") not in ("T0", "T1")
                        or self._is_externally_tainted(owner_comm_db)
                    ):
                        recipient_tainted = True
                if (
                    decision.allow and self._permissions.grant_active(grant)
                    and not recipient_tainted
                    and all(part.recipient == owner for part in texts if isinstance(part, _Unsaid))
                ):
                    record.status = "running"  # The runtime's taken or refusal event settles the row.
                    input_num = session.sent + 1
                    session.answer_receipts[input_num] = (record, texts[0] if steer else None)
                    if has_tainted:
                        self._pending_input_taint.setdefault(owner, {})[input_num] = session.session_id
                    return "\n\n".join(texts)
                record.status = "denied"
                if recipient_tainted:
                    record.reason = "tainted_before_delivery"
                if not decision.allow and decision.reason != DENIED_BY_SETTINGS:
                    return withheld(texts, unavailable)
                return withheld(texts)

            # A prompt can start a new task. It must not inherit this delivery as
            # the audit parent of everything the recipient does afterwards.
            yield render

    async def _send_text(
        self,
        runtime: Any,
        session: _Session,
        command: str,
        text: str,
        *,
        opening: bool = False,
        wakes: Iterable[int] | None = None,
        human: bool | None = None,
    ) -> bool:
        """Send and count the text; return False when an answer needs routing to the current run.

        Counted before it is sent: the end of a run that has not taken it may
        be handled while the command is on its way. ``opening`` says that
        the text opens the commission (a ``prompt``): the runtime keeps it
        word for word when it sums the conversation up.

        ``wakes`` are the wake requests whose text this brings (those of
        the text itself when it is a ``_Handed``): they are on their way
        from here until the runtime says that this text, by its number,
        is in the session's conversation (``_on_taken``). A session that
        closes before that has them put back.

        ``human`` says whether a person wrote the text; left out, a text
        that brings wake requests is taken for one nobody wrote (a note
        from another session, a time that has come), and so is a
        ``_Unsaid`` (the answer of a copy of another session); every
        other for the user's. The runtime is told only where it is not: a note
        carries nobody's permissions, and the run it starts is not one
        the user spoke in.
        """
        if human is None:
            human = not isinstance(text, (_Handed, _Unsaid, _Found, _NonHumanNote))
        if isinstance(text, _Unsaid):
            live = self._permissions.current_run(session.commission_id)
            async with self._answer_delivery(session, [text]) as render:
                if (
                    live() and self._sessions.get(session.commission_id) is session and not session.closing
                    and (session.stands is None or session.stands.status not in ENDED_STATUSES)
                ):
                    return await self._send_text(runtime, session, command, render([text], steer=command == "steer"), opening=opening, wakes=wakes, human=False)
            return False
        said = {} if human else {"human": False}
        riding = list(wakes if wakes is not None else getattr(text, "wakes", ()))
        session.sent += 1
        number = session.sent
        session.serial += 1
        serial = session.serial
        session.numbered[serial] = number
        if riding:
            session.handed[number] = riding
        if isinstance(text, self._TaintedNote):
            self._pending_input_taint.setdefault(session.commission_id, {})[number] = session.session_id
        session.idle = False
        # A steer to an idle session starts a new run. An answer arriving
        # meanwhile must then wait for that run to end (``held_answer``)
        # rather than be sent as a prompt the busy session refuses.
        woke = command == "steer" and session.run_ended
        if woke:
            session.run_ended = False
        try:
            if opening:
                session.opening_sent = True
                await runtime.prompt(session.session_id, text, opening=True, serial=serial, **said)
            else:
                await getattr(runtime, command)(session.session_id, text, serial=serial, **said)
        except BaseException:
            # By its own number: another text may have been sent meanwhile.
            failed_num = session.numbered.get(serial)
            failed = session.answer_receipts.pop(failed_num, None)
            if failed_num is not None:
                self._withdraw_pending_space(session.commission_id, failed_num)
            _withdraw(session, serial)
            if opening:
                session.opening_sent = False
            if woke:
                session.run_ended = True
            if failed is not None:
                await call_audit.finish_call(failed[0], "failed")
            raise
        return True

    def _keep_unsent(self, session: _Session) -> None:
        """Keep what the user said that a failed start did not get into the session, for the next start.

        What this start was to send, then what was passed on since, in the
        order it came: the next start sends it ahead of what it is given.
        Called once the failure is written, so what came meanwhile is kept too.
        A session closed by a stop keeps nothing: its commission is over.

        What wake requests brought is not kept: the commission is over,
        or is about to be, and they are pending again for whatever their
        session is at next (``_return_untaken``). Kept here as well, the
        same text would be said a second time when this commission is
        taken up again, and its being taken would count for a request
        that is another commission's by then.
        """
        commission_id = session.commission_id
        if session.closing and not session.keep_notes:
            session.carried = []
            return
        session.keep_notes = True
        unsent = [*session.carried, *self._notes.pop(commission_id, [])]
        session.carried = []
        kept = [text for text in unsent if not isinstance(text, _Handed)]
        if len(kept) != len(unsent) and not self._closed:
            # Looked up in the ledger, and not put back from what the text
            # names: one that was put back already (the session refused it)
            # may be on its way to another commission by now.
            self._spawn(self._return_untaken(commission_id, self._ledger.fired_mark()))
        if kept:
            self._carried[commission_id] = [*self._carried.get(commission_id, []), *kept]

    def _cancel_control_calls(self, commission_id: str) -> None:
        session = self._sessions.get(commission_id)
        if session is not None:
            for record, grant in session.control_calls.values():
                self._permissions.release_grant(grant)
                self._settle_call_soon(record, "cancelled")
            session.control_calls.clear()

    def _settle_call_soon(self, record: call_audit.Call, status: str) -> None:
        settlement = asyncio.create_task(call_audit.finish_call(record, status))
        self._control_settlements.add(settlement)
        settlement.add_done_callback(self._control_settlements.discard)

    def _finish_control_event(self, session: _Session, event: dict[str, Any]) -> None:
        pending = session.control_calls.pop(str(event.get("tool_call_id", "")), None)
        if pending is not None:
            record, grant = pending
            self._permissions.release_grant(grant)
            self._settle_call_soon(record, "failed" if event["is_error"] else "completed")

    def _close_answer_receipts(self, session: _Session) -> None:
        for record, _ in session.answer_receipts.values():
            self._settle_call_soon(record, "cancelled")
        session.answer_receipts.clear()

    def _discard(self, commission_id: str) -> None:
        """Give a commission's place back: its session is not, or no longer, open in a runtime for it.

        The commission goes on holding its session until it is known to be
        over (``_settle_hold``): one that waits for an answer keeps it.
        """
        self._cancel_control_calls(commission_id)
        session = self._sessions.pop(commission_id, None)
        if session is not None:
            if session.handing_back is not None and session.session_id in self._tainted_sessions:
                # Preserve commission-level taint so ``_wake_working()`` propagates it to
                # the source session only if hand-back actually queues findings (not if cancelled).
                self._tainted_commissions.add(commission_id)
            session.first_output.set()
            self._close_answer_receipts(session)
        # Drop both slot-ephemeral and round-ephemeral tables from the shared lifecycle spec;
        # terminal-only markers (e.g. ``_voice_dispatched``, ``_tainted_commissions``) stay
        # until ``_on_commission_change`` observes ``done`` / ``cancelled``.
        cleanup_commission_state(self, commission_id, CleanupScope.SLOT_EPHEMERAL, CleanupScope.ROUND_EPHEMERAL)
        self._drop_search_ruling(commission_id)
        desk = getattr(self, "plugin_desk", None)
        if desk is not None:
            # Not the checks it has yet to take up: it may only be waiting for the user (dropped once it is over).
            desk.forget(commission_id, checks=False)
        if self._gateway is not None:
            self._gateway.revoke(commission_id)
        session_id = session.session_id if session is not None else self._session_of.get(commission_id)
        if session_id and not self._closed:
            pending_gen = self._unpersisted_tainted_sessions.get(session_id)
            if pending_gen is not None:
                self._spawn_persist_session_taint(session_id, True, gen=pending_gen)
            self._spawn(self._settle_hold(session_id))

    async def _settle_hold(self, session_id: str) -> None:
        """Let a session go once the commission that holds it is over and has left the runtime.

        Until then nothing else is worked on in it: the next commission of
        the session would find a runtime session still closing, or take its
        turn in the middle of a question and its answer. Over means done,
        failed, stopped, or blocked (a blocked commission is taken up again
        when the user says more of it, and queues for its session then like
        any other). The session's status is written while it is still held.
        """
        commission_id = self._held_by.get(session_id)
        if commission_id is None or self._closed or self._in_hand_for(commission_id, session_id):
            return
        commission = await self._ledger.get(commission_id)
        if self._held_by.get(session_id) != commission_id:
            # Let go meanwhile, by another look at the same hold, and maybe
            # taken by the next commission: its status is that one's to say.
            return
        try:
            # By what the commission is when this is written, not by what
            # was read above: it may have been taken up again since (an
            # answer came), and is then at work, which is on record. What
            # follows goes by that same read, not a later one: a commission
            # that ended right after it had its session's status left as it
            # was, and keeps the hold for the look its end brings, which
            # writes the status. Let go here, that look would find the hold
            # gone and write nothing, and the session would stay ``running``.
            commission = await self._ledger.settle_session(session_id, commission_id)
        except Exception:  # noqa: BLE001 - the status is for showing; the hold is what counts
            # The hold is let go all the same: left here, nothing else
            # would ever start in the session.
            logger.warning("noting where a session stands failed", exc_info=True)
        # Looked at again: it may have been taken up, or let go, meanwhile.
        if self._held_by.get(session_id) != commission_id or self._closed or self._in_hand_for(commission_id, session_id):
            return
        same_session = (
            commission is not None
            and commission.session_id == session_id
            and self._session_of.get(commission_id, session_id) == session_id
        )
        if same_session and commission.status not in ENDED_STATUSES and not commission.resting:
            # It waits for the user, or for task agents it started.
            return
        # (One that rests lets its session go like one that is over: nobody
        # is at work on it until what it waits for comes, which may be
        # hours, and other commissions of the session are worked on
        # meanwhile. Woken, it waits for its session like any other.)
        del self._held_by[session_id]
        if commission is not None and commission.status in ("done", "cancelled"):
            self._prune_terminal_session_of(commission_id, session_id)
        if same_session and not commission.resting:
            # Nothing more is asked of the user for it, and nobody is told
            # to hand anything over: it is over (taken up again, a stuck
            # one is asked about anew). A resting commission stays in the
            # same round until it ends, so its usage refusal and remaining
            # wind-up requests stay on record.
            self._usage_settled(commission)
        if self._queue:
            self._spawn(self._start_next())
        # A note that waited because this commission was in the way may go now.
        self._kick_waker()
        # What its requests used that the ledger did not take is tried again.
        self._settle_usage_of(session_id)
        unused_copy = self._unused_ask_copies.pop(session_id, None)
        if unused_copy is not None:
            await self._discard_copy(unused_copy)
        else:
            await self._schedule_idle_compact(session_id)
        self._prune_idle_session_state(session_id)

    def _settle_hold_of(self, commission_id: str) -> None:
        """Have the hold on a commission's session looked at again, if it holds one.

        For where a commission leaves the hands it was in (the queue, a
        start or a queueing under way) with no runtime session of its own
        to end: whoever looked while it was in hand left the hold alone,
        and nobody would look again. The session would stay held by a
        commission that is over, and nothing else would ever start in it.
        """
        session_id = self._session_of.get(commission_id)
        if session_id is not None and self._held_by.get(session_id) == commission_id and not self._closed:
            self._spawn(self._settle_hold(session_id))

    def _on_commission_change(self, commission: Commission, previous: str | None) -> None:
        """A ledger listener: a commission that held its session without a place in a runtime is over."""
        if previous == "waiting_user" and not self._closed:
            # What was kept back while it waited for the user may go now.
            self._kick_waker()
        live = self._sessions.get(commission.id)
        if live is not None:
            live.stands = commission
        # What follows for the git worktree it was worked on in, and for a leader's team.
        self._tree_commission_changed(commission, previous)
        if commission.status != "working":
            self._clear_doing_state(commission.id)
        if commission.status in ENDED_STATUSES:
            self._side_said.pop(commission.id, None)
            if commission.id not in self._sessions:
                self._notes.pop(commission.id, None)
                if not commission.session_id or self._held_by.get(commission.session_id) != commission.id:
                    self._usage_settled(commission)
        if commission.status in ("done", "cancelled"):
            desk = getattr(self, "plugin_desk", None)
            if desk is not None:
                # The checks it did not take up are for nobody now. (One blocked or failed may be
                # taken up again when the user says more: its checks are kept for that.)
                desk.forget(commission.id)
            cleanup_commission_state(self, commission.id, CleanupScope.COMMISSION_TERMINAL)
            self._prune_terminal_session_of(commission.id, commission.session_id)
        if (
            commission.status in ENDED_STATUSES
            and previous not in ENDED_STATUSES
            and not self._closed
            and commission.route == "task_agent"
            and commission.session_id
            and _carried_on(commission)
        ):
            self._spawn(self._ended_in_copy(commission.session_id))
        if (
            commission.status in ENDED_STATUSES
            and previous not in ENDED_STATUSES
            and not self._closed
            # Only a task agent's commission is handed anything: one that a
            # plugin carries out has no session to hand it to, and is not
            # looked up for nothing.
            and commission.route == "task_agent"
            and commission.session_id
        ):
            self._spawn(self._return_untaken(commission.id, self._ledger.fired_mark()))
        session_id = commission.session_id
        if (
            not self._closed
            and session_id
            and commission.status in ENDED_STATUSES
            and self._held_by.get(session_id) == commission.id
            and not self._in_hand_for(commission.id, session_id)
        ):
            self._spawn(self._settle_hold(session_id))

    async def _release(self, commission_id: str) -> None:
        """Forget a session that is gone and give its place to the next in the queue.

        Called while a runtime event is handled. The next session is started
        as a task of its own, which shutting down waits for: waiting here for
        it to come up would hold up every other event meanwhile.
        """
        session = self._sessions.get(commission_id)
        # What was sent to the session and not seen taken goes back with it,
        # however it went (a runtime whose process is gone says so with an
        # error, and no ``closed`` follows): nothing is left on record as
        # handed to a session that is not there.
        back = [wake for wakes in session.handed.values() for wake in wakes] if session is not None else []
        if session is not None:
            if session.pr_repair is not None:
                await self._record_pr_repair_delivery(session.pr_repair)
            session.handed = {}
            # What copies finished that it was told of and did not take: told
            # with the next commission opened in it, or steered in again.
            for told in [*session.copies_told.values(), session.copies_dropped]:
                self._copies_on_the_way.difference_update(told)
            session.copies_told, session.copies_dropped = {}, []
            handed_back = [pair for pairs in session.handed_told.values() for pair in pairs] + session.handed_dropped
            session.handed_told, session.handed_dropped = {}, []
            if handed_back and session.session_id:
                # Told again, should they still wait for it then (``_tell_of_copies``).
                self._handed_back_news[session.session_id] = [
                    *handed_back,
                    *self._handed_back_news.get(session.session_id, []),
                ]
        if commission_id in self._queue or commission_id in self._requeueing:
            # Queued to be taken up again: drop slot-ephemeral state while keeping
            # round-ephemeral tables (candidates, excerpts, rulings, queue predicates)
            # for the next attempt. It goes on holding its session (unless it already
            # moved out of an old copy).
            self._cancel_control_calls(commission_id)
            if session is not None:
                session.first_output.set()
                self._close_answer_receipts(session)
            self._sessions.pop(commission_id, None)
            cleanup_commission_state(self, commission_id, CleanupScope.SLOT_EPHEMERAL)
            if (
                session is not None
                and session.session_id
                and self._held_by.get(session.session_id) == commission_id
            ):
                if commission_id in self._deferred_queued:
                    del self._held_by[session.session_id]
                elif session.session_id != self._session_of.get(commission_id) and not self._closed:
                    self._spawn(self._settle_hold(session.session_id))
            if self._gateway is not None:
                self._gateway.revoke(commission_id)
        else:
            self._discard(commission_id)
            if session is None or not session.keep_notes:
                dropped = self._notes.pop(commission_id, [])
                back.extend(wake for text in dropped for wake in getattr(text, "wakes", ()))
        if back and not self._closed:
            await self._put_back(back)
        if self._queue and not self._closed:
            self._spawn(self._start_next())

    async def _start_next(self) -> None:
        """Give free places to queued commissions, in the order they were queued."""
        # Those found, on a second look, to have to wait for another that changes files in their project.
        waits: set[str] = set()
        # How many places there are now, temporary raises counted in.
        await self._read_limit(give_out=False)
        # A session a commission waits for while the user is asked about it may have come free:
        # what is asked is taken back, and nothing starts in that session until that is seen
        # to. Before places are looked at: taken back though none is free for it to start at.
        # (Whoever lets a session go has places given out anew, so this comes by; one let go
        # while this waits below is seen by that, and the commission itself takes no place
        # meanwhile, ``_session_free_for``.)
        self._beside_came_free()
        while not self._closed and len(self._sessions) < self.limit:
            # One whose old session is still on its way out keeps its turn;
            # it is started when that session has gone. So does one whose
            # session another commission holds: it is next when that one is
            # over, and those behind it in other sessions go ahead meanwhile.
            commission_id = next(
                (
                    item
                    for item in self._queue
                    if item not in self._sessions and item not in waits and self._session_free_for(item)
                ),
                None,
            )
            if commission_id is None:
                return
            # Whether its session changes files in a project is looked at once more, as it is
            # about to start: its preset may say otherwise than when it was queued (a template
            # changed meanwhile), and it is opened by what the preset says now.
            await self._note_writer(self._session_of.get(commission_id))
            # A raise may have run out while that was read (or while the last one started).
            await self._read_limit(give_out=False)
            if self._closed or len(self._sessions) >= self.limit:
                # The last place went to another while that was read: it stays queued, for the next one that comes free.
                return
            if commission_id not in self._queue or commission_id in self._sessions:
                # Taken, or gone, while that was read.
                continue
            if not self._session_free_for(commission_id):
                waits.add(commission_id)
                continue
            # (From the looks above to the place being taken below nothing is awaited.)
            queued_wanted = self._queued_wanted.get(commission_id)
            if queued_wanted is not None and not queued_wanted():
                # Pin permanently unwanted before awaiting ledger cancellation so a
                # transient DB error can retry cancellation without ever starting it.
                self._queued_wanted[commission_id] = lambda: False
                try:
                    queued = await self._ledger.get(commission_id)
                    if (
                        queued is not None and queued.status == "queued"
                        and not await self._restore_unstarted_pr_repair(queued)
                    ):
                        await self._ledger.transition(
                            commission_id, "cancelled", reason=_STOPPED_MEANWHILE_REASON, only_from=("queued",),
                        )
                except Exception:  # noqa: BLE001 - keep queued state retryable on transient ledger failure
                    logger.warning(
                        "cancelling unwanted queued commission %s failed; keeping retryable",
                        commission_id,
                        exc_info=True,
                    )
                    waits.add(commission_id)
                    self._deferred_queued.add(commission_id)
                    if self._on_deferred_queue is not None:
                        self._on_deferred_queue()
                    continue
                if commission_id in self._queue:
                    self._queue.remove(commission_id)
                self._queued_wanted.pop(commission_id, None)
                self._queued_ready.pop(commission_id, None)
                self._deferred_queued.discard(commission_id)
                self._resume.pop(commission_id, None)
                self._discard(commission_id)
                continue
            queued_ready = self._queued_ready.get(commission_id)
            if queued_ready is not None and not queued_ready():
                waits.add(commission_id)
                self._deferred_queued.add(commission_id)
                if self._on_deferred_queue is not None:
                    self._on_deferred_queue()
                continue
            self._queue.remove(commission_id)
            self._queued_wanted.pop(commission_id, None)
            self._queued_ready.pop(commission_id, None)
            self._deferred_queued.discard(commission_id)
            if self._take_place(commission_id):
                with call_audit.commission_entry():
                    await self._start(
                        commission_id,
                        prompt=self._resume.pop(commission_id, None),
                        still_wanted=queued_wanted,
                        still_ready=queued_ready,
                    )
            else:
                # Its session is not known, which every way into the queue
                # sees to: it must not stay queued for nobody.
                logger.error("queued commission %s has no session to start in", commission_id)
                self._resume.pop(commission_id, None)
                await self._fail(
                    commission_id, "the task agent could not be started: its session is not known", said="start"
                )

    def leader_asks_moot(self, lanlan_name: str, project: str) -> list[str]:
        """Take back what the user is asked about a leader for a project that has one by now; returns the commissions asked about.

        The user made its leader themselves meanwhile. Each of those
        commissions is placed once its question is answered
        (whatever with: whoever calls this sees to that), as things
        stand then, and nothing is on record of an answer of the
        user's to a question they did not answer.
        """
        moot = []
        for commission_id, whose in list(self._leader_asks.items()):
            asking = self._asking_beside.get(commission_id)
            if whose == (lanlan_name, project) and asking is not None and not asking.withdrawn:
                asking.withdrawn = "moot"
                moot.append(commission_id)
        return moot

    def _note_merged_said(self, commission_id: str, opens: bool) -> None:
        """Keep which merges a commission's first message tells of: those read for it, where it opens with what a session is told."""
        told = self._merged_ids.get(commission_id) if opens else None
        if told:
            self._merged_said[commission_id] = list(told)
        else:
            self._merged_said.pop(commission_id, None)

    async def _note_members(self, project: str | None, sessions: set[str], guessed: set[str]) -> None:
        """Look at each of these sessions for whether it changes files in a project, with none starting there meanwhile.

        For task agents that became a project's members together: until
        all of them are noted, none that changes files starts in the
        project (``_noting``). ``guessed`` are those counted as ones
        that change files before this was awaited, each of which is
        taken off again when it does not.
        """
        fence = RefCountFence(self._noting).hold(project) if project else contextlib.nullcontext()
        try:
            with fence:
                for other in sessions:
                    await self._note_writer(other, guessed=other in guessed, batch=True)
        finally:
            # What waited is looked at once, now that all of them are noted.
            if self._queue and not self._closed:
                self._spawn(self._start_next())

    async def _know_session(self, commission_id: str) -> bool:
        """Make a commission's session known to this manager, from the ledger; False for a commission without one.

        For a commission that is taken up again: this process may never
        have handed it to a task agent itself.
        """
        if commission_id in self._session_of:
            # Whether it changes files in a project is looked at as well: after a restart nothing
            # is noted yet, and a commission taken up again comes by here and not by ``_give_session``.
            await self._note_writer(self._session_of[commission_id])
            return True
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent":
            return False
        try:
            await self._give_session(commission)
        except _LeaderAsk as ask:
            # One that never started and is taken up again (it failed while the user was asked,
            # with the host that asked): nobody is asked here, and it is placed as in a project
            # that is to have no leader, as where nobody can be asked.
            self._leader_rulings[commission_id] = (False, ask.wanted)
            try:
                await self._give_session(commission)
            finally:
                self._leader_rulings.pop(commission_id, None)
        # (Taken up again, it is not looked at for another member: ``_try_beside`` is for what is handed over.)
        self._apart.pop(commission_id, None)
        return commission_id in self._session_of

    # -- events -----------------------------------------------------------

    async def _flush(self, session: _Session) -> None:
        """Write buffered text and tool output as event rows."""
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS

        rows: list[tuple[str, dict[str, Any]]] = []
        if session.text:
            text = "".join(session.text)
            session.text.clear()
            session.text_size = 0
            for start in range(0, len(text), TASK_AGENT_EVENT_TEXT_MAX_CHARS):
                rows.append(("text", {"text": text[start : start + TASK_AGENT_EVENT_TEXT_MAX_CHARS]}))
        for call_id, parts in session.updates.items():
            text = "".join(parts)
            # Of long output the end is what shows where the tool stands.
            rows.append(
                (
                    "tool_update",
                    {
                        "tool_call_id": call_id,
                        "tool_name": session.update_names.get(call_id, ""),
                        "text": text[-TASK_AGENT_EVENT_TEXT_MAX_CHARS:],
                    },
                )
            )
        session.updates.clear()
        session.update_names.clear()
        if rows:
            await self._ledger.append_events(session.commission_id, rows)

    @staticmethod
    def _compact(event: dict[str, Any]) -> dict[str, Any]:
        """Return the event without ids the row already has, long strings cut."""
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS

        compact: dict[str, Any] = {}
        if event.get("type") == "tool_start" and str(event.get("tool_name") or "") == "capability_call":
            cap_target = extract_capability_target(event.get("args"))
            if cap_target:
                compact["capability_target"] = cap_target[:256]
        for key, value in event.items():
            if key in ("type", "session_id", "_taint_tracked"):
                continue
            if isinstance(value, (dict, list)):
                dumped = json.dumps(value, ensure_ascii=False, default=str)
                if len(dumped) > TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                    value = dumped[:TASK_AGENT_EVENT_TEXT_MAX_CHARS] + "…"
            elif isinstance(value, str) and len(value) > TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                value = value[:TASK_AGENT_EVENT_TEXT_MAX_CHARS] + "…"
            compact[key] = value
        return compact

    async def _handle(self, event: dict[str, Any]) -> None:
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS

        kind = event.get("type")
        spoken_of = str(event.get("session_id") or "")
        if kind == "ephemeral_answer":
            ask_id = str(event.get("ask_id") or "")
            if event.get("error") and not event.get("cancelled") and event.get("model_attempted"):
                eph_session = next(
                    (item for item in self._sessions.values() if item.session_id == spoken_of),
                    None,
                )
                eph_model = str(event.get("error_model") or "")
                if not eph_model and eph_session is not None and eph_session.model is not None and len(eph_session.model) >= 2:
                    eph_model = str(eph_session.model[1] or "")
                self._record_token_tracker_error(
                    model=eph_model or "task_agent",
                    call_type="task_agent_ephemeral",
                )
            waiter = self._ephemeral_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(event)
            return
        if kind == "error" and event.get("command") == "ask_ephemeral":
            ask_id = str(event.get("ask_id") or "")
            waiter = self._ephemeral_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(
                    {
                        "ask_id": ask_id,
                        "answer": "",
                        "needs_disk": False,
                        "cancelled": False,
                        "error": str(event.get("message") or "ask_ephemeral rejected by runtime"),
                    }
                )
            return
        forking = self._forks.get(spoken_of)
        if forking is not None and (kind == "forked" or (kind == "error" and event.get("command") == "fork")):
            # The runtime's word on a session it was asked to make from another.
            if not forking.done():
                forking.set_result(event)
            return
        given_up = self._forks_given_up.get(spoken_of)
        if given_up is not None and (kind == "forked" or (kind == "error" and event.get("command") == "fork")):
            # Its making was no longer waited for, and the runtime is
            # through with it now: what it wrote is on no record, and
            # nothing would ever come by it to remove it.
            # Whichever it said: a copy that failed may have left what
            # it could not remove itself. And what cannot be removed now
            # either is still this host's to remove (``_remove_fork_dir``).
            # Among what shutting down waits for before it is taken off
            # the list of what shutting down removes: the host may be
            # shutting down this moment, and would be gone, with the
            # copy on neither, before it is removed. Not waited for
            # here: what the runtimes say next (what a request used,
            # among it) is not held up by a directory that is slow to
            # go, or tried again.
            self._remove_fork_dir_soon(spoken_of, given_up)
            del self._forks_given_up[spoken_of]
            return
        service = self._service.get(spoken_of)
        if service is not None:
            # Of a session the host has open by itself: no commission's.
            # Record service usage right on the event pump so ``_caught_up()``
            # waits for token metering before any subsequent ``_cb_budget`` probe.
            if kind == "usage":
                svc_meta = getattr(self, "_service_free", {}).get(spoken_of)
                if svc_meta is not None:
                    svc_free, svc_fb_free, svc_usage_key = svc_meta
                    is_fb = bool(event.get("fallback"))
                    uses_free = svc_fb_free if is_fb else svc_free
                    tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                    if tracker_meta is not None:
                        svc_primary_model, svc_fallback_model, svc_call_type = tracker_meta
                        svc_model_name = (
                            svc_fallback_model if is_fb and svc_fallback_model else svc_primary_model
                        )
                    else:
                        svc_model_name, svc_call_type = "", "task_agent_precompact"
                    await self._record_service_usage(
                        spoken_of,
                        event,
                        free=uses_free,
                        usage_key=svc_usage_key,
                        model_name=svc_model_name,
                        call_type=svc_call_type,
                    )
                    return
            if kind == "model_fallback":
                tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                if tracker_meta is not None:
                    svc_primary_model, _svc_fallback_model, svc_call_type = tracker_meta
                else:
                    svc_primary_model, svc_call_type = "", "task_agent_precompact"
                fallback_from = str(event.get("from_model") or svc_primary_model or "task_agent")
                self._record_token_tracker_error(model=fallback_from, call_type=svc_call_type)
                logger.warning(
                    "task agent service %s fell back from %s to %s (reason=%s, status=%s)",
                    spoken_of,
                    event.get("from_model"),
                    event.get("to_model"),
                    event.get("reason") or "unknown",
                    event.get("status_code"),
                )
                return
            if kind == "model_error":
                tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                if tracker_meta is not None:
                    svc_primary_model, _svc_fallback_model, svc_call_type = tracker_meta
                else:
                    svc_primary_model, svc_call_type = "", "task_agent_precompact"
                err_model = str(event.get("model") or svc_primary_model or "task_agent")
                self._record_token_tracker_error(model=err_model, call_type=svc_call_type)
                return
            service.put_nowait(event)
            return
        # A runtime speaks of sessions; what it says is about the commission
        # that holds the session.
        session = self._sessions.get(self._held_by.get(spoken_of, ""))
        if session is None:
            # Process-level messages, and events of sessions already released.
            return
        if kind in ("text", "tool_start", "usage", "ended", "error") and not (
            kind == "error" and event.get("command") == "start" and session.dsh_refused
        ):
            session.first_output.set()
        refused: list[int] = []
        refused_answer = None
        if kind == "ended":
            # In hand from here on, before anything is awaited (the first
            # of the writes below may be the one that does not answer):
            # see ``_Session.ending``.
            session.ending = event
        elif kind == "error":
            # Out of the count from here on, likewise: stopped at a write
            # below as the host shuts down, what the runtime says next to
            # be taken would be taken for the text it refused.
            if event.get("command") in ("prompt", "steer", "follow_up", "redirect") and session.sent > 0:
                serial = _number(event.get("serial"))
                refused_num = session.numbered.get(serial) if serial is not None else session.sent
                if refused_num is not None:
                    self._withdraw_pending_space(session.commission_id, refused_num)
            refused_answer = _refused_answer(session, event)
            refused = _refusal(session, event)
            if refused_answer is not None:
                self._settle_call_soon(refused_answer[0], "failed")
            self._copies_dropped(session)
        if kind in ("tool_start", "tool_end") and not event.get("_taint_tracked"):
            self._track_external_taint(event)
        if kind == "tool_start":
            tool_name = str(event.get("tool_name") or "")
            raw_args = event.get("args")
            if tool_name == "monitor" or (
                tool_name in ("bash", "pwsh")
                and isinstance(raw_args, dict)
                and raw_args.get("run_in_background") is True
            ):
                # Mark at least one live background job/monitor mid-turn so idle
                # waiting_user unload cannot tear down the session before EndedEvent.
                session.waking_jobs = max(session.waking_jobs, 1)
            if tool_name == "read" and isinstance(raw_args, dict):
                raw_path = raw_args.get("file_path") or raw_args.get("path")
                if isinstance(raw_path, str) and raw_path.strip().lower().endswith(".md"):
                    call_id = str(event.get("tool_call_id") or "")
                    self._pending_space_reads.setdefault(session.commission_id, {})[call_id] = raw_path.strip()
        if kind == "tool_end":
            tool_name = str(event.get("tool_name") or "")
            if tool_name == "read" and self._space is not None:
                pending_reads = self._pending_space_reads.get(session.commission_id)
                call_id = str(event.get("tool_call_id") or "")
                raw_read_path = pending_reads.pop(call_id, None) if pending_reads is not None else None
                if pending_reads is not None and not pending_reads:
                    self._pending_space_reads.pop(session.commission_id, None)
                if raw_read_path is not None:
                    auth_paths = self._authorized_space_reads.get(session.commission_id)
                    resolved_read_path: str | None = None
                    expected_read_token: Any = None
                    matched_auth = False
                    resolved_raw_path: str = raw_read_path
                    if not os.path.isabs(raw_read_path):
                        workdir = self._session_workdirs.get(session.commission_id)
                        if workdir:
                            resolved_raw_path = os.path.join(workdir, raw_read_path)
                    if auth_paths:
                        raw_norm = os.path.normcase(os.path.normpath(resolved_raw_path))
                        matched_idx: int | None = None
                        if call_id:
                            for idx, cand in enumerate(auth_paths):
                                if isinstance(cand, tuple) and len(cand) >= 3 and cand[2] == call_id:
                                    matched_idx = idx
                                    break
                        if matched_idx is None:
                            for idx, cand in enumerate(auth_paths):
                                if isinstance(cand, tuple) and len(cand) >= 3 and cand[2]:
                                    continue
                                cand_path = cand[0] if isinstance(cand, tuple) else cand
                                if os.path.normcase(os.path.normpath(cand_path)) == raw_norm:
                                    matched_idx = idx
                                    break
                        if matched_idx is not None:
                            cand = auth_paths.pop(matched_idx)
                            if isinstance(cand, tuple):
                                resolved_read_path = cand[0]
                                expected_read_token = cand[1]
                            else:
                                resolved_read_path = cand
                                expected_read_token = None
                            matched_auth = True
                        if not auth_paths:
                            self._authorized_space_reads.pop(session.commission_id, None)
                    if not event.get("is_error") and not self._closed:
                        # If space-read authorization ran but read_token() failed to capture an
                        # entry identity, skip recording telemetry rather than writing unverified stats.
                        if matched_auth and expected_read_token is None:
                            candidate_path = ""
                        else:
                            candidate_path = resolved_read_path or resolved_raw_path
                        if candidate_path:
                            read_task = self._spawn(
                                self._record_space_read(candidate_path, session.commission_id, expected_read_token)
                            )
                            self._space_read_tasks.add(read_task)
                            read_task.add_done_callback(self._space_read_tasks.discard)
            if session.control_calls:
                self._finish_control_event(session, event)
        if session.untaken_answer is not None and _shows_work_taken(event, session.sent):
            session.untaken_answer = None
        if kind == "taken":
            taken_num = _number(event.get("inputs"))
            if taken_num is not None:
                if taken_num > session.taken:
                    session.taken = taken_num
                # Commit confirmed input taint synchronously before any await inside
                # ``_on_taken`` so cancellation during shutdown cannot drop it.
                self._commit_pending_input_taint(session.commission_id, taken_num)
                repair = self._pr_repair_prompt_taken(session, taken_num)
                if repair is not None:
                    await self._record_pr_repair_delivery(repair)
            await self._on_taken(session, event)
            if taken_num is not None:
                await self._note_space_delivered(session, number=taken_num)
            return
        # A dsh device-view acknowledgement comes from a model step for this
        # commission. It can precede usage on a long opening prompt. Idle
        # maintenance and a built-in snapshot catch-up do not acknowledge input.
        working = _shows_run_at_work(event) or (kind == "compacted" and session.runtime_name == RUNTIME_DSH and session.sent > 0)
        if kind != "ended" and working:
            # A run is under way, also one the session began by itself (a
            # background job of its own finished).
            session.idle = False
        at_work = session.sent > 0 and working
        if session.carries_on_for is not None:
            # Before anything is written: a write that fails below would
            # leave a call that hands the commission back unnoticed.
            self._watch_copy(session, event)
        if at_work:
            session.carried = []
            if session.session_id in self._copy_news and session.carries_on_for is None:
                # News from copies held for it while it waited, or rested.
                self._news_of_copies(session.session_id)
            # Its model answered, or was asked: its conversation went where this start sent it.
            # (Not by its opening being in its transcript, which a run that fails before its
            # first request leaves there too: ``_note_opened``.)
            await self._note_ran_on(session)
        if kind == "usage":
            # Counted whether or not it can be noted among the commission's
            # events (a request with no text in front of it is the first
            # the host sees of a run, so that the commission was opened
            # is noted here as well): a ledger that does not take a note
            # may take what was used a moment later, and what it does
            # not take is owed. Left out when a note fails, the request
            # would be missing from the account, and from what the limit
            # goes by. What the noting failed with is raised as before,
            # once it is counted.
            try:
                if at_work:
                    await self._note_opened(session)
                await self._flush(session)
                await self._ledger.append_event(session.commission_id, str(kind), self._compact(event))
            finally:
                await self._on_usage(session, event)
            return
        if kind == "model_error":
            err_model = str(
                event.get("model")
                or (session.model[1] if session.model is not None and len(session.model) >= 2 else "")
                or "task_agent"
            )
            if event.get("ephemeral"):
                err_call_type = "task_agent_ephemeral"
            elif event.get("summary"):
                err_call_type = "task_agent_compact"
            else:
                err_call_type = "task_agent"
            self._record_token_tracker_error(model=err_model, call_type=err_call_type)
            return
        if kind == "model_fallback":
            try:
                if at_work:
                    await self._note_opened(session)
                await self._flush(session)
                await self._ledger.append_event(session.commission_id, str(kind), self._compact(event))
            finally:
                await self._on_model_fallback(session, event)
            return
        if at_work:
            try:
                await self._note_opened(session)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the end of a run is acted on all the same, see below
                if kind not in ("ended", "error"):
                    raise
                # Like the event itself where it cannot be put on record:
                # an end that is not acted on would leave the senders of
                # what the run took without word, and the session's place
                # held. That the commission was opened is noted later.
                logger.warning("noting that a commission was opened failed; its run's end is acted on all the same", exc_info=True)
        if kind == "text":
            delta = str(event.get("delta") or "")
            session.text.append(delta)
            session.text_size += len(delta)
            if session.text_size >= TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                await self._flush(session)
            return
        if kind == "tool_update":
            call_id = str(event.get("tool_call_id") or "")
            session.updates.setdefault(call_id, []).append(str(event.get("text") or ""))
            session.update_names[call_id] = str(event.get("tool_name") or "")
            return
        try:
            await self._flush(session)
            await self._ledger.append_event(session.commission_id, str(kind), self._compact(event))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - what the event means is acted on all the same, see below
            if kind not in ("ended", "error"):
                raise
            # That a run or the session ended, or that the session refused
            # what it was sent, is not on record. It is acted on all the
            # same: left at that, what the session was handed would stay on
            # record as on its way with nobody to put it back, and a
            # session that is gone would keep its place.
            logger.warning("putting a runtime event (%s) on record failed; it is acted on all the same", kind, exc_info=True)
        if kind == "report":
            await self._on_report(session, event)
        elif kind in ("tool_start", "tool_end"):
            self._schedule_doing_update(session.commission_id)
        elif kind == "ended":
            await self._on_ended(session, event)
        elif kind == "error":
            await self._on_error(session, event, refused)
            if refused_answer is not None:
                envelope = refused_answer[1]
                if envelope is not None and not envelope.retried and not self._closed:
                    envelope.retried = True
                    self._spawn(self._wake_closed_parent(session.commission_id, envelope))
        elif kind == "model_capability":
            await self._on_model_capability(session, event)
        elif kind == "compacted":
            # A summary made in the course of a commission ends the count
            # of failed ones while idle (``_idle_compact_failures``).
            self._idle_compact_failures.pop(session.session_id, None)
            if not event.get("staged"):
                self._last_cache_request_at.pop(session.session_id, None)
                await self._ledger.update_session(session.session_id, compacted_at=self._ledger._clock())

    def _clear_doing_state(self, commission_id: str) -> None:
        """Drop throttled HUD ``doing`` state and cancel any trailing timer for ``commission_id``."""
        timers = getattr(self, "_doing_pending_timers", None)
        if isinstance(timers, dict):
            handle = timers.pop(commission_id, None)
            if handle is not None:
                handle.cancel()
        last_sent = getattr(self, "_doing_last_sent_at", None)
        if isinstance(last_sent, dict):
            last_sent.pop(commission_id, None)
        last_text = getattr(self, "_doing_last_text", None)
        if isinstance(last_text, dict):
            last_text.pop(commission_id, None)

    def _doing_now(self) -> float:
        """Return monotonic event-loop seconds for HUD ``doing`` throttling."""
        return asyncio.get_running_loop().time()

    def _schedule_doing_timer(self, delay: float, callback: Callable[[], None]) -> Any:
        """Schedule a trailing HUD ``doing`` callback on the running event loop."""
        return asyncio.get_running_loop().call_later(delay, callback)

    def _schedule_doing_update(self, commission_id: str) -> None:
        """Schedule a throttled (<= 1 Hz) event-driven HUD ``doing`` refresh for ``commission_id``."""
        if getattr(self, "_on_doing", None) is None or getattr(self, "_closed", False):
            return
        from config.nekopower_settings import TASK_AGENT_HUD_DOING_THROTTLE_SECONDS

        try:
            now = self._doing_now()
        except RuntimeError:
            return
        throttle = max(0.0, float(TASK_AGENT_HUD_DOING_THROTTLE_SECONDS))
        last_sent = self._doing_last_sent_at.get(commission_id)
        if last_sent is None or (now - last_sent) >= throttle:
            pending = self._doing_pending_timers.pop(commission_id, None)
            if pending is not None:
                pending.cancel()
            self._doing_last_sent_at[commission_id] = now
            self._spawn(self._push_doing(commission_id))
            return
        if commission_id not in self._doing_pending_timers:
            delay = max(0.01, throttle - (now - last_sent))

            def _fire(cid: str = commission_id) -> None:
                self._doing_pending_timers.pop(cid, None)
                if self._closed or self._on_doing is None:
                    return
                try:
                    self._doing_last_sent_at[cid] = self._doing_now()
                except RuntimeError:
                    return
                self._spawn(self._push_doing(cid))

            try:
                self._doing_pending_timers[commission_id] = self._schedule_doing_timer(delay, _fire)
            except RuntimeError:
                return

    async def _push_doing(self, commission_id: str) -> None:
        """Read recent tool calls and emit the deduplicated HUD ``doing`` line."""
        callback = self._on_doing
        if callback is None or self._closed:
            return
        from nekopower.host.commission_archive import extract_doing_step

        try:
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.status != "working" or commission.parent_id is not None:
                self._clear_doing_state(commission_id)
                return
            calls = await self._ledger.latest_tool_calls(commission_id)
            doing = extract_doing_step(commission, calls)
            if doing == self._doing_last_text.get(commission_id):
                return
            self._doing_last_text[commission_id] = doing
            callback(commission_id, doing)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort HUD hint never breaks runtime event pump
            logger.debug("pushing HUD doing update for commission %s failed", commission_id, exc_info=True)

    async def _record_space_read(self, candidate_path: str, commission_id: str, expected_token: Any) -> None:
        """Record best-effort space entry read telemetry off the event pump with a strict timeout."""
        if self._space is None:
            return
        try:
            if await asyncio.wait_for(self._space.contains(candidate_path), timeout=5.0):
                await asyncio.wait_for(
                    self._space.record_read(candidate_path, commission_id, expected_token=expected_token),
                    timeout=5.0,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort telemetry never breaks event handling
            logger.debug("recording space read telemetry for %s failed", candidate_path, exc_info=True)

    def _withdraw_pending_space(self, commission_id: str, refused_num: int) -> None:
        """Drop or shift staged space marks/prefetches/taint when a sent message is refused."""
        staged_fp = self._pending_space_fp.get(commission_id)
        if staged_fp is not None:
            num, fp = staged_fp
            if num == refused_num:
                self._pending_space_fp.pop(commission_id, None)
            elif num > refused_num:
                self._pending_space_fp[commission_id] = (num - 1, fp)
        staged_pre = self._pending_prefetched.get(commission_id)
        if staged_pre is not None:
            num, keys = staged_pre
            if num == refused_num:
                self._pending_prefetched.pop(commission_id, None)
            elif num > refused_num:
                self._pending_prefetched[commission_id] = (num - 1, keys)
        staged_taint = self._pending_input_taint.get(commission_id)
        if staged_taint:
            shifted: dict[int, str] = {}
            for num, sid in staged_taint.items():
                if num == refused_num:
                    continue
                shifted[num - 1 if num > refused_num else num] = sid
            if shifted:
                self._pending_input_taint[commission_id] = shifted
            else:
                self._pending_input_taint.pop(commission_id, None)

    def _commit_pending_input_taint(self, commission_id: str, number: int | None) -> None:
        """Synchronously promote staged input taint up to ``number`` onto the commission and session."""
        staged_taint = self._pending_input_taint.get(commission_id)
        if not staged_taint:
            return
        delivered_nums = [num for num in staged_taint if number is None or num <= number]
        for num in delivered_nums:
            sid = staged_taint.pop(num)
            self._mark_tainted(commission_id, sid)
        if not staged_taint:
            self._pending_input_taint.pop(commission_id, None)

    async def _note_space_delivered(self, session: _Session, *, number: int | None = None) -> None:
        """Commit staged space marks, prefetched keys, and answer taint once the runtime accepts their message."""
        staged_fp = self._pending_space_fp.get(session.commission_id)
        if staged_fp is not None and (number is None or number >= staged_fp[0]):
            self._pending_space_fp.pop(session.commission_id, None)
            await self._record_space_marks(session.session_id, staged_fp[1])
        staged_pre = self._pending_prefetched.get(session.commission_id)
        if staged_pre is not None and (number is None or number >= staged_pre[0]):
            self._pending_prefetched.pop(session.commission_id, None)
            if staged_pre[1]:
                self._prefetched_by_session.setdefault(session.session_id, set()).update(staged_pre[1])
        self._commit_pending_input_taint(session.commission_id, number)

    async def _note_opened(self, session: _Session) -> None:
        """Put on record that a commission's opening message is in its session.

        Written once the session is seen to have taken it. A commission
        that is taken up again is then not told a second time what it is;
        one whose start failed before that is.
        """
        await self._note_started_as(session)
        if not session.opening_sent:
            return
        session.opening_sent = False
        try:
            await self._ledger.append_event(session.commission_id, "opened", {"session_id": session.session_id})
        except asyncio.CancelledError:
            raise
        except Exception:
            # Not on record: noted with the next event of the session.
            session.opening_sent = True
            raise
        # What copies of the session finished, said with that message: left
        # among what an opening tells until it is on record as told, so that
        # it is not steered in meanwhile (``_tell_of_copies``).
        for told in list(self._forks_said.get(session.commission_id, ())):
            try:
                await self._ledger.append_event(told, "told_to_session", {"commission_id": session.commission_id})
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a session was told of what a copy of it did failed", exc_info=True)
        self._forks_said.pop(session.commission_id, None)
        # And what its leader handed over, said with the same message.
        for told, ending in list(self._handed_said.get(session.commission_id, ())):
            try:
                # With the ending it was told of: one that ended anew since is told once more.
                await self._ledger.append_event(
                    told, "told_to_leader", {"commission_id": session.commission_id, "ending": ending}
                )
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a leader was told what came of a commission it handed over failed", exc_info=True)
        self._handed_said.pop(session.commission_id, None)
        # And whom its task agent took over, said with the same message.
        merged = self._merged_said.pop(session.commission_id, None)
        if merged:
            try:
                await self._ledger.merged_told(merged)
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a task agent was told whom it took over failed", exc_info=True)

    async def _note_started_as(self, session: _Session) -> None:
        """Put on record which preset a session's task agent was started under, where a start has that to say.

        The preset the start opened it as (``Session.preset_told``):
        what the next start tells a change by. Where the first message
        of the start tells the task agent of a change, this is called
        once the session is seen to have taken that message
        (``_note_opened``), so that a message that never reached it is
        said again. Not written, it is noted with the next event of the
        session; never, the task agent is told of the change once more.
        """
        preset = session.started_as
        if preset is None:
            return
        session.started_as = None
        try:
            await self._ledger.preset_was_told(session.session_id, preset)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - noted with the next event, or told once more with the next start
            session.started_as = preset
            logger.warning("noting the preset a session was started under failed", exc_info=True)

    async def _note_ran_on(self, session: _Session) -> None:
        """Put on record that a session's task agent ran on the model this start sent it to, where a start has that to say.

        Called once an event shows a run of the start at work
        (``_Session.started_on``, ``_shows_run_at_work``): its model
        was asked, so its conversation went there. Not written, it is noted with the next such
        event; never, the session is not summed up while idle until a
        start says so (``_idle_model``).
        """
        ident = session.started_on
        if ident is None:
            return
        session.started_on = None
        try:
            await self._ledger.model_ran(session.session_id, ident)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - noted with the next event; until then it is not summed up while idle
            session.started_on = ident
            logger.warning("noting the model a session was started on failed", exc_info=True)

    def _summary(self, text: str) -> str:
        from config.nekopower_settings import TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        return truncate_to_tokens(text, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS)

    def _push_milestone(self, session: _Session, summary: str) -> None:
        """Tell the HUD the milestone a task agent reported while it goes on working.

        It is on record already, as the report it is, under the commission
        its session works on (``Ledger.latest_milestone`` reads it back for a
        query, and for a card made anew). So the card is told whatever session
        reported it, a copy too: a copy works on a commission of its own,
        queued behind the session it was made of, and that commission's card
        and a query are to say the same of it.
        """
        callback = getattr(self, "_on_milestone", None)
        if callback is None or self._closed:
            return
        from config.nekopower_settings import MILESTONE_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        text = truncate_to_tokens(" ".join(summary.split()), MILESTONE_MAX_TOKENS)
        if not text:
            return
        try:
            callback(session.commission_id, text)
        except Exception:  # noqa: BLE001 - showing it must not disturb the work
            logger.debug("a milestone listener failed", exc_info=True)

    async def _on_report(self, session: _Session, event: dict[str, Any]) -> None:
        status = str(event.get("status") or "")
        summary = str(event.get("summary") or "")
        details = str(event.get("details") or "")
        if status == "progress":
            self._push_milestone(session, summary)
            return
        if session.handing_over is not None:
            # Handed over already: whoever has it now reports on it.
            return
        commission_id = session.commission_id
        if status == "waiting":
            if session.carries_on_for is not None and session.handing_back is not None:
                # Handed back already: the session itself goes on with it,
                # and asks what it needs to there.
                return
            question = {"kind": "report", "question": summary, "details": details, "id": uuid.uuid4().hex}
            moved = await self._ledger.transition(
                commission_id,
                "waiting_user",
                reason="the task agent needs an answer",
                # (A report of a run on its way out, whose commission was queued again meanwhile, is
                # refused, as it was before a queued commission could wait for the user at all.)
                only_from=("working",),
                pending_question=json.dumps(question, ensure_ascii=False),
            )
            if moved.applied and moved.commission is not None:
                session.awaiting_prompt = True
                session.question_id = question["id"]
                session.run_ended = False
                session.held_answer = None
                if session.carries_on_for is not None and session.handing_back is None:
                    # A copy that was to hand its commission back asked the
                    # user instead: what it is to do next is the answer's to
                    # say. A call that changes something after it hands the
                    # commission back anew.
                    session.hand_back, session.hand_back_left, session.findings = None, None, []
                await self._reporter.question(moved.commission, question)
            return
        target = _REPORT_TO_STATUS.get(status)
        if target is None:
            return
        text = f"{summary}\n{details}" if details else summary
        if session.carries_on_for is not None and (session.hand_back is not None or session.handing_back is not None):
            # A copy that called a tool which changes something, and reports
            # (done, stuck) all the same: the change was not made, so the
            # commission is not over. What it reports is what it found, and
            # it goes back to the session itself as any copy that called
            # such a tool does.
            if session.handing_back is None:
                # What it wrote since it was told to write down what it found
                # came in pieces as it was streamed: joined as it came.
                found = "".join(session.findings).strip()
                await self._hand_back_or_later(session, said=f"{found}\n{text}".strip() if found else text)
            return
        raw_artifacts = event.get("artifacts")
        report_artifacts = (
            [str(item).strip() for item in raw_artifacts if isinstance(item, str) and item.strip()]
            if isinstance(raw_artifacts, list)
            else []
        )
        sent_before = session.sent
        pr_permit = session.pr_permit if event.get("create_pr") is True else None
        session.pr_permit = None
        await self._takes_its_question_back(session, status)
        if target == "done" and await self._lands_first(
            session,
            text=text,
            reason=f"the task agent reported {status}",
            delivery=event.get("delivery"),
            artifacts=report_artifacts,
            pr_repository=session.pr_repository if event.get("create_pr") is True else "",
            pr_permit=pr_permit,
        ):
            # Worked on in a git worktree: what it changed is landed in its
            # project's directory first, and the commission is done then.
            return
        await self._end(
            commission_id,
            target,
            reason=f"the task agent reported {status}",
            text=text,
            suggested_delivery=event.get("delivery"),
            result_summary=self._summary(text),
            report_artifacts=report_artifacts,
            unless=(lambda: session.sent != sent_before) if target == "done" else None,
        )

    async def _takes_its_question_back(self, session: _Session, status: str) -> None:
        """A session that stands at a question it put to the user reports its commission over: the question is taken back.

        One that waits for an answer is given a turn by what a task
        agent it started hands back (``_tell_parent``), and may find in
        that turn that it needs no answer any more: the work is done, or
        it cannot be. So may one that said it waits when it only waited
        for its task agents. A commission that waits for the user is not
        ended by a report as it stands (the ledger refuses it), and
        would stay at a question nobody needs answered. It is set back
        to work first, by which the question is gone from its card, and
        the report is then acted on as any.

        Not where the user answered meanwhile and the answer is kept for
        the end of this run (``held_answer``) or on its way
        (``untaken_answer``): what the user said is not passed over. The
        report is refused as before, and the answer is the session's
        next work.
        """
        if not session.awaiting_prompt or session.held_answer is not None or session.untaken_answer is not None:
            return
        commission_id = session.commission_id
        # Before anything is awaited: an answer that comes in while the ledger is written is
        # not taken for a question that is being taken back (``answer`` turns it away, and what
        # the user said in chat is said to the commission as anything else is). Taken, it
        # would be kept for the end of a run whose commission is over by then, and reach nobody.
        asked, session.question_id = session.question_id, ""
        session.awaiting_prompt = False
        try:
            moved = await self._ledger.transition(
                commission_id, "working", reason="the task agent went on without the answer", only_from=("waiting_user",)
            )
        except BaseException:
            session.awaiting_prompt, session.question_id = True, asked
            raise
        if not moved.applied:
            # Not at a question by the ledger: nothing to take back, and the report is acted on as it would be.
            return
        try:
            await self._ledger.append_event(commission_id, "question_withdrawn", {"question": asked, "report": status})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - for the record; the report is acted on all the same
            logger.warning("noting that commission %s took its question back failed", commission_id, exc_info=True)

    async def _run_over(self, commission_id: str) -> None:
        """A commission's run is over: what lasted for the run ends with it.

        That is the desktop and the browser it occupied (another commission
        may have them now), and what the user allowed "once" for the
        keyboard and mouse and for the browser.
        """
        self._cancel_control_calls(commission_id)
        self._permissions.end_run(commission_id)
        if self._leases is not None:
            self._leases.release(commission_id)
        session = self._sessions.get(commission_id)

        def discard_source(receipt):
            if session is not None:
                session.job_sources.pop(receipt, None)

        await self._execution_audit.end_run(commission_id, discard_source)

    async def _remind_of_window(self, session: _Session, base_url: Any, model: Any, was: int) -> None:
        """Have the user told, once for each model, that its window is smaller than was assumed.

        The sessions of the model are managed for the smaller window from
        now on without anyone doing anything; the user is told so that
        they set the model's context length themselves. Said to her, with
        her next turn (``Reporter.note``): no model is called for it.
        """
        from config.prompts.prompts_nekopower_brain import MODEL_WINDOW_REMINDER_FALLBACK_EN

        window = await self._model_capabilities.claim_window_reminder(base_url, model)
        if window is None:
            return
        try:
            commission = await self._ledger.get(session.commission_id)
            if commission is None:
                raise LookupError("the commission that learned it is gone")
            model_name = str(model or "")
            text = MODEL_WINDOW_REMINDER_FALLBACK_EN.format(
                model=model_name, was=was, window=window
            )
            ui_notice = {
                "parts": [
                    {
                        "key": "agent.hudNotice.modelWindowReminder",
                        "params": {"model": model_name, "was": was, "window": window},
                        "fallback": text,
                    }
                ]
            }
            await self._reporter.note(
                commission.lanlan_name,
                about="context_window",
                text=text,
                ui_notice=ui_notice,
                commission=commission,
            )
        except asyncio.CancelledError:
            # Shutting down: not told, so not on record as told.
            self._model_capabilities.unclaim_window_reminder(base_url, model)
            raise
        except Exception:  # noqa: BLE001 - not told this time: told with the next refusal
            logger.warning("telling the user of the window of the task agent model failed", exc_info=True)
            self._model_capabilities.unclaim_window_reminder(base_url, model)
            return
        # Written down once it is written out. Stopped in between, the user
        # is told a second time rather than never.
        await self._model_capabilities.confirm_window_reminder(base_url, model, window)

    async def _on_model_capability(self, session: _Session, event: dict[str, Any]) -> None:
        """Remember what a session learned about its model: that it takes no pictures, or how small its window is."""
        window = event.get("context_window")
        if window is not None and self._model_capabilities is not None and session.model is not None:
            # The session manages its conversation for that window already;
            # sessions started for this model later are given it from the start.
            base_url, model = session.model
            try:
                # What its sessions are managed for when nothing was learned:
                # what the user set, else the preset.
                described = await self._model_capabilities.describe_window(base_url, model)
                was = int(described.get("set") or described["default"])
                if await self._model_capabilities.note_context_window(base_url, model, window):
                    logger.info("task agent model %s states a window of %s tokens; used from now on", model, window)
                await self._remind_of_window(session, base_url, model, was)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - learned again from the next refusal
                logger.warning("remembering the window of the task agent model failed", exc_info=True)
        if event.get("supports_images") is not False:
            return
        if self._gateway is not None:
            # For this session at once: its screenshots no longer reach the
            # model, so the tools that work from them are of no use to it.
            self._gateway.images_refused(session.commission_id)
        if event.get("lasting") is False or self._model_capabilities is None or session.model is None:
            # Said of this session's pictures only: nothing about the model.
            return
        base_url, model = session.model
        try:
            if await self._model_capabilities.note_images_refused(base_url, model, event.get("reason")):
                logger.info("task agent model %s takes no pictures; tools that need them are left out from now on", model)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - learned again from the next refusal
            logger.warning("remembering that the task agent model takes no pictures failed", exc_info=True)

    async def _on_model_fallback(self, session: _Session, event: dict[str, Any]) -> None:
        """Log a runtime single-hop availability fallback without exposing credentials."""
        fallback_from = str(
            event.get("from_model")
            or (session.model[1] if session.model is not None and len(session.model) >= 2 else "")
            or "task_agent"
        )
        if event.get("ephemeral"):
            fb_call_type = "task_agent_ephemeral"
        elif event.get("summary"):
            fb_call_type = "task_agent_compact"
        else:
            fb_call_type = "task_agent"
        self._record_token_tracker_error(model=fallback_from, call_type=fb_call_type)
        logger.warning(
            "task agent %s fell back from %s to %s (reason=%s, status=%s, window_shrunk=%s, compacted=%s)",
            session.session_id,
            event.get("from_model"),
            event.get("to_model"),
            event.get("reason") or "unknown",
            event.get("status_code"),
            bool(event.get("window_shrunk")),
            bool(event.get("compacted")),
        )

    async def _on_ended(self, session: _Session, event: dict[str, Any]) -> None:
        """Act on the end of a run, or of the session; nothing is handed to the session while this looks.

        What a run's end means takes a few looks at the ledger to tell
        (is the commission done, does it rest, does it wait for task
        agents). Something steered into the session in between would
        start a run that this then closes, and be lost with it. Whether
        the session took more than the run that ended (``inputs`` against
        ``sent``) is read first thing, before anything is awaited, and
        from then until this returns ``_hand_to`` keeps back what waits.
        """
        session.settling += 1
        try:
            # Whoever wrote to the session and asked to hear back is told
            # that the turn is over, and what came of it: once, by the host,
            # with no model asked. Of the notes this run took, which the
            # event bounds (the texts the session had taken when the run
            # ended): where something said meanwhile has begun another run,
            # that one tells of its own notes with its own words, and not
            # of these. (An end that names no number is the session's: of
            # all it took.)
            upto = _number(event.get("inputs"))
            said = str(event.get("text") or "")
            if upto is not None:
                # What the run took is not refused any more.
                _not_refused(session, upto)
                if event.get("reason") == "completed":
                    await self._note_space_delivered(session, number=upto)

            async def told() -> None:
                self._end_kept(session, event)
                # Not in hand any more from here on, for shutting down to
                # keep a second time: what is told next is kept where it
                # is cut off (``_turn_over``).
                session.ending = None
                await self._turn_over(session, said, upto)

            try:
                await self._act_on_end(session, event)
            except asyncio.CancelledError:
                if self._closed:
                    # Cut off as the host shuts down (whoever handles the
                    # events was stopped while the ledger was asked). The
                    # run is over and took what it took: kept, with its
                    # words, where shutting down writes it before the
                    # ledger is closed.
                    self._owe_turn(session, said, upto)
                raise
            except Exception:
                # What the end means could not be made out (the ledger was
                # not to be read, asked again as it was). The run is over
                # all the same, and took the notes it took: their senders
                # are told of it, with these words, now or once the ledger
                # can be written. Left to a later run, they would be told
                # with that run's words, or of nothing.
                await told()
                raise
            await told()
        finally:
            session.settling -= 1

    def _end_kept(self, session: _Session, event: dict[str, Any]) -> None:
        """Keep what the senders of a run's notes are told of it, for a text that is said to be taken after it.

        With how the commission stands as the run is over, and not as a
        later run leaves it. Of a run that names texts it leaves open
        (``open_inputs``): only of those can it be said later that the
        run took them. Kept for as long as one of them is still open
        here, however many runs come and go before it is heard of
        (``_ends_kept``); a run that names none keeps nothing.
        """
        named = event.get("open_inputs")
        left = frozenset(number for number in (named if isinstance(named, list) else ()) if _number(number) is not None)
        said = str(event.get("text") or "")
        session.ends.append((_number(event.get("run")), left, *self._told(said, session.stands)))
        _ends_kept(session)

    async def _act_on_end(self, session: _Session, event: dict[str, Any]) -> None:
        from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

        commission_id = session.commission_id
        reason = event.get("reason")
        if "waking_jobs" in event and isinstance(event.get("waking_jobs"), int):
            session.waking_jobs = max(0, int(event["waking_jobs"]))
        if reason != "closed" and event.get("redirected") is True:
            # Soft redirect (LOOP-16): the runtime ended the previous turn to
            # launch the redirected turn inside this exact hot session; keep
            # the commission working and do not close the session.
            return
        if reason == "aborted" and session.unloaded_for_wait:
            # Idle waiting_user runtime unload (MULTI-09): wait for the
            # matching ``closed`` event to release the slot while keeping
            # the commission in ``waiting_user`` on the ledger.
            return
        if session.wind_up_left is not None:
            # A run of one that was told to hand over what it has is over.
            # Given more of the same round (it asked the user something,
            # and is answered), it is told again: see ``_wind_up_step``.
            session.wind_up_told_again = False
        if session.closing and reason == "error" and event.get("error") == PROCESS_EXITED_ERROR:
            # A close was asked for, and the runtime process went away
            # before answering it: the close will not come back. It ends
            # as that close would have, an answer it held included; the
            # commission's status is the close's business, not an error's.
            # Any other error while closing is followed by the close's own end.
            reason = "closed"
        inputs = event.get("inputs")
        # The end of a run that took fewer texts than were sent is followed
        # by another run, which may be under way already and using what this
        # one would let go of. Only an end that leaves the session idle, or
        # gone, ends what lasted for the run.
        if not (reason == "completed" and isinstance(inputs, int) and inputs < session.sent):
            self._graceful_wind_up.pop(commission_id, None)
            await self._run_over(commission_id)
        if session.handing_back is not None:
            # A copy that handed its commission back (``_hand_back``): what
            # its run says as it stops decides nothing, and once it is
            # closed the commission goes on in the session itself.
            if reason == "closed":
                await self._handed_back(session)
            return
        if session.handing_over is not None:
            # A leader that handed its commission over (``_cb_hand_over``):
            # what its run says as it stops decides nothing. The session is
            # closed, and once it is the commission goes on in the task
            # agent it was handed to.
            if reason == "closed":
                await self._handed_over(session)
            elif not session.closing:
                try:
                    await self._close_session(session)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - asked again by a task of its own
                    logger.warning(
                        "closing a leader's session to hand its commission over failed; asked again", exc_info=True
                    )
                    self._spawn(self._close_leader_later(session))
            return
        if reason == "closed":
            # Put back unsent wake requests before claiming kept/unloaded
            # answers so any answer arriving during `_put_back` is captured
            # and handed to cold resume rather than dropped when the slot releases.
            handed = [wake for wakes in session.handed.values() for wake in wakes]
            session.handed = {}
            if handed and not self._closed:
                # (Shutting down, they stay as they are: on record as on
                # their way, which the next process puts right.)
                await self._put_back(handed)
            # An answer kept for a run that never came is not lost with the
            # session: it takes the commission up again from its transcript.
            kept, session.held_answer = session.held_answer, None
            # An answer submitted during idle waiting_user unload handoff is
            # forwarded directly to cold resume once the slot is released.
            unloaded, session.unloaded_answer = session.unloaded_answer, None
            # An answer already sent but not taken: the refusal that would
            # fail the commission now finds no session and is ignored, so
            # without this it would stay working for nobody.
            untaken, session.untaken_answer = session.untaken_answer, None
            if not await self._release_and_handoff_closed_answer(
                commission_id, kept=kept, unloaded=unloaded, untaken=untaken
            ):
                if (
                    not self._closed
                    and session.keep_notes
                    and not session.unloaded_for_wait
                    and self._notes.get(commission_id)
                ):
                    self._spawn(self._handoff_preserved_notes(commission_id))
            return
        commission = await self._looked(lambda: self._ledger.get(commission_id))
        if commission is None:
            return
        if reason == "completed":
            if isinstance(inputs, int) and inputs < session.sent:
                # Text sent after this run had finished (a result from a
                # task agent it started, or something the user said) started
                # another run. That run's end decides; this one's is kept in
                # case the text is refused and no such run comes.
                session.held_end = event
                return
            session.held_end = None
            if (
                commission.status == "working"
                and session.keep_notes
                and self._notes.get(commission_id)
                and not session.closing
                and self._runtime_of(session) is not None
            ):
                # Pending post-answer notes are awaiting retry: drain them onto the
                # live session before letting this run complete or close the session.
                before_sent = session.sent
                await self._drain_steered_notes(commission_id, session)
                if session.sent > before_sent:
                    session.held_end = event
                    return
                if self._notes.get(commission_id):
                    try:
                        await self._close_session(session)
                    except Exception:  # noqa: BLE001 - retry task remains responsible for handoff
                        logger.warning(
                            "closing session %s with undelivered post-answer notes failed",
                            commission_id,
                            exc_info=True,
                        )
                    return
            if session.hand_back is not None and await self._hand_back_or_later(session, said=str(event.get("text") or "")):
                # A copy that was told to write down what it found for the
                # session itself did, and ended its run: handed back. So is
                # one whose run ended right after the call that changes
                # something (it made as many requests as it may), before
                # it was told: what it said last is what it found.
                return
            if commission.status == "waiting_user" and session.awaiting_prompt:
                # It asked for an answer and stopped; the session stays for the answer.
                session.run_ended = True
                if session.held_answer is not None:
                    await self._deliver_answer(session, session.held_answer)
                return
            if commission.status == "working" and session.wind_up_left is not None:
                # It was told to hand over what it has, the user having
                # allowed no more to be used, and ended its run without a
                # closing report: its last words are what it handed over,
                # and the commission is stuck, not done. Whatever task
                # agents it started are not waited for.
                event_text = str(event.get("text") or "")
                if event_text:
                    text, shown, ui_notice = event_text, None, None
                else:
                    text, shown, ui_notice = await self._usage_stopped_notice(commission)
                await self._end(
                    commission_id,
                    "blocked",
                    reason=_USAGE_REASON,
                    text=text,
                    shown=shown,
                    ui_notice=ui_notice,
                    result_summary=self._summary(text),
                )
            elif commission.status == "working":
                if self._run_over_in_tree(session, event):
                    # It said it is done, in a git worktree, and what it
                    # changed is being landed: that decides, and its session
                    # stays for what a clash may send it back to.
                    return
                # A blocked child has reported already and its session is
                # gone; it produces nothing more to wait for.
                if await self._looked(lambda: self._ledger.select(parent_id=commission_id, statuses=_STILL_WORKING)):
                    # Task agents it started are still at work. Their results
                    # arrive as messages and start its next run; it is not done.
                    session.idle = not (isinstance(inputs, int) and inputs < session.sent)
                    if not session.idle:
                        # Something was sent while the ledger was asked: a
                        # run is on its way. This end is kept for where that
                        # text is refused, and the session idle after all.
                        session.held_end = event
                    return
                if await self._rests(session, commission, event):
                    # It asked to be woken (a time it set, word of a note it
                    # sent) and that is still to come: it is not done either.
                    return
                if isinstance(inputs, int) and inputs < session.sent:
                    # Something was said to the session while the ledger was
                    # asked (it may have been asked more than once): a run
                    # is under way again, and ended here it would be closed
                    # under that run. Its end decides, as where this was
                    # seen at the outset.
                    session.held_end = event
                    return
                # The run ended without a closing report: its last words are the result.
                text = str(event.get("text") or "")

                def went_on() -> bool:
                    return isinstance(inputs, int) and inputs < session.sent

                if not went_on() and await self._lands_first(
                    session, text=text, reason="the run completed", run_over=True
                ):
                    # Worked on in a git worktree: done once what it changed is landed.
                    session.idle = True
                    return
                # (Writing it asks the ledger once more, and again where
                # that fails: looked at there too, for what is said to the
                # session in that while. What is said after that look waits
                # until it is written: ``hold``.)
                ended = await self._end(
                    commission_id,
                    "done",
                    reason="the run completed",
                    text=text,
                    result_summary=self._summary(text),
                    unless=went_on,
                    hold=True,
                )
                if not ended and went_on():
                    session.held_end = event
                    return
        elif reason == "aborted":
            if not session.wound_up:
                # (One the host ended itself, for what it used, was put
                # down as stuck before its run was stopped: it stays so.)
                await self._end(commission_id, "cancelled", reason="the run was stopped", text="")
        elif reason == "error":
            if event.get("error") != PROCESS_EXITED_ERROR and (
                event.get("model_error") is True or event.get("stop_reason") == "error"
            ):
                err_model = str(event.get("error_model") or "")
                if not err_model and session.model is not None and len(session.model) >= 2:
                    err_model = str(session.model[1] or "")
                self._record_token_tracker_error(
                    model=err_model or "task_agent",
                    call_type="task_agent",
                )
            error_kind = event.get("error_kind")
            if isinstance(error_kind, str) and error_kind:
                try:
                    await self._ledger.append_event(
                        commission_id,
                        "error_classified",
                        {"error_kind": error_kind, "error": str(event.get("error") or "")[:300]},
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - classification note is diagnostic only
                    logger.debug("noting classified error failed", exc_info=True)
            if session.sent == 0:
                # Ended before its prompt was sent (the runtime process
                # went away meanwhile): what it was to send is kept, and
                # again once the failure is written, for what came meanwhile.
                self._keep_unsent(session)
                error = str(event.get("error") or "")
                # Nothing of it was taken: it did not start, rather than stop.
                await self._fail(commission_id, error or "the run failed", said="start", detail=error, free=session.free)
                self._keep_unsent(session)
            else:
                # A run takes its prompt into the session's transcript before
                # its first model request, and the next start goes on from
                # that transcript: what was kept is there, and is not sent
                # again; nor is what the commission is, if this run took that.
                session.carried = []
                if event.get("error") != PROCESS_EXITED_ERROR:
                    try:
                        await self._note_opened(session)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - the run failed all the same, see below
                        # What the run failed with is what is written and
                        # acted on: the commission fails and its session is
                        # let go. That it was opened is noted with a later
                        # event, as where any event fails to note it.
                        logger.warning("noting that a commission was opened failed; its run failed all the same", exc_info=True)
                # (Said by the host for a runtime process that went away:
                # nothing tells how far that got with what it was sent. What
                # the commission is, is then said again when it is taken up;
                # twice in the transcript does less harm than not at all.)
                error = str(event.get("error") or "")
                await self._fail(commission_id, error or "the run failed", said="run", detail=error, free=session.free)
        await self._end_what_it_started(commission_id)
        await self._close_session(session)

    async def _end_what_it_started(self, commission_id: str) -> None:
        """End the task agents a commission that is over had started: they must not go on working for nobody.

        For any end: of a run (``_act_on_end``), at a landing, of the quota
        partway through (``_on_usage``), or of the usage the user allowed
        (``_wind_up_step``). How it ended is written by now, and the caller
        sees to its own session as it does once this returns (closes it, or,
        at a landing, waits for these to be gone from their runtime before
        what was changed is merged). These ends come once, so
        what the ledger is asked, and each one's stop, is tried again after
        a failure (``_looked``). Each by itself: one that cannot be stopped
        this moment does not leave the others at work, nor keep the
        commission's own session open; nor does a ledger that cannot say
        what it started (left open, the session would keep its place for a
        commission that is over, and the senders of its notes would hear
        nothing). One whose stop cannot be written, even asked again, is
        closed all the same: left open, it would go on working, and using
        requests, for a commission that is over (on record it stays at work,
        and can still be stopped). One whose stop is refused because it
        ended meanwhile, some other way, is not closed: its session is its
        own, and its own end lets it go. Every failure is logged and none is
        raised: no caller has anyone to hand it to (the runtime that asks
        ``_cb_budget`` takes a failure for room to go on, and would make the
        request it asked about; ``_pump_events`` would only log it).

        Not one whose work is done and waits in its git worktree for the
        user (held back, or not landed): it is stuck over that alone, and
        is done once the user has it landed. That is looked at as its stop
        is written (``_stopped_with_parent``), not read once before: one
        that comes to wait meanwhile is not missed, one taken up again
        meanwhile is not passed by, and a ledger that cannot be read does
        not make it look like none. Where its stop cannot be written at all,
        one that is stuck may be such a one, and is left as it is (it is not
        at work): as it stands then, read again (``_stands_stuck``).
        """
        what = "for a commission that is over"
        try:
            started = await self._looked(
                lambda: self._ledger.select(parent_id=commission_id, statuses=ACTIVE_STATUSES), what=what
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - its own session is closed all the same
            logger.warning("finding what commission %s started failed", commission_id, exc_info=True)
            return
        for child in started:
            try:
                moved = await self._looked(lambda child=child: self._stopped_with_parent(child.id), what=what)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - see below
                logger.warning("writing that commission %s stopped with its parent failed", child.id, exc_info=True)
                if await self._stands_stuck(child):
                    # Stuck, so not at work: it may be one whose changes wait in its worktree for
                    # the user, which cannot be told with the ledger as it is. It is left as it is.
                    continue
                # Else it is closed all the same.
            else:
                if moved is None:
                    # The user's decision on its worktree is being carried out this moment.
                    continue
                if not moved.applied and moved.commission is not None and moved.commission.status != "cancelled":
                    # It ended meanwhile, some other way, or its changes wait in its worktree for
                    # the user: its session is its own. (One that is gone from the ledger meanwhile
                    # is closed all the same: nothing is its own any more.)
                    continue
            try:
                # Asked again as well: stopping it reads and writes the ledger before its session
                # is closed (what it started in turn), and is safe to do twice.
                await self._looked(lambda child=child: self.abort(child.id), what=what)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the others are stopped all the same
                logger.warning("stopping commission %s with its parent failed", child.id, exc_info=True)

    async def _stands_stuck(self, child: Commission) -> bool:
        """Whether a task agent whose stop could not be written stands stuck now; as it was read where that cannot be told.

        Read again, once: taken up again since it was read (queued, or at
        work), it is to be stopped, and one that came to be stuck since is
        not. Where it cannot be read either, it is taken as it was read;
        gone from the ledger, it is not stuck.
        """
        try:
            current = await self._ledger.get(child.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - taken as it was read
            logger.warning("reading commission %s again failed; it is taken as it was read", child.id, exc_info=True)
            return child.status == "blocked"
        return current is not None and current.status == "blocked"

    async def _stopped_with_parent(self, commission_id: str) -> Transition | None:
        """Write that a task agent stopped with its parent, unless its changes wait in its worktree for the user.

        Whether they do is looked at in the transaction that writes it
        (``Ledger.transition``'s ``unless_waiting_in_tree``): a worktree
        that comes to wait a moment before is not missed. None, with
        nothing written, while the user's decision on its worktree is
        carried out (``_decided_for``): the worktree may be on record as
        being landed by then, or be gone, with it not done yet. That is
        looked at each time this is asked, with nothing awaited before the
        write is asked for, and the user's decision is in hand
        (``_tree_in_hand``) before its worktree is written as being landed.
        A landing that writes how it ends this moment (``_landing_ends``,
        ``_nothing_more_said``) is waited for first, and it is looked at as
        that leaves it: left for the user, its worktree is on record as
        waiting before it is on record as stuck, and in between it is still
        at work; put down as done, it is over; and should the landing give
        way to more that was said to it, it is at work, and stopped. (What
        that landing writes waits, as it tells the parent, only for a
        landing of the parent's own; none of the ends this is asked from is
        within one.)

        Only one still under way is written (``only_from``): one that ended
        meanwhile is refused with nothing put on its record, as one that
        waits in its worktree is; one stopped already is refused as such.
        """
        await self._landing_end_written(commission_id)
        if commission_id in self._decided_for.values():
            return None
        return await self._ledger.transition(
            commission_id, "cancelled", reason="its parent finished", only_from=ACTIVE_STATUSES,
            unless_waiting_in_tree=True,
        )

    @staticmethod
    async def _looked(look: Callable[[], Awaitable[Any]], *, what: str = "at the end of a run") -> Any:
        """Read the ledger for what the end of a run means, asking again after a failure before giving up.

        The end of a run comes once. Given up on at the first failure to
        read, its commission would stay at work with nobody at it; the
        ledger is asked a few more times, a short while apart
        (``REST_LOOK_RETRY_DELAYS``), and only the last failure is the
        caller's. ``what`` says in the log what the ledger was read for.
        """
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        for delay in (*REST_LOOK_RETRY_DELAYS, None):
            try:
                return await look()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - asked again; the last failure is the caller's
                if delay is None:
                    raise
                logger.warning("reading the ledger %s failed; it is asked again", what, exc_info=True)
                await asyncio.sleep(delay)

    async def _on_error(self, session: _Session, event: dict[str, Any], refused: list[int]) -> None:
        """Act on a command the runtime refused; ``refused`` is what the text it refused had brought (``_refusal``)."""
        command = event.get("command")
        # What the runtime said, if it said anything: only that is passed on to
        # her as the error. The fallback is for the record.
        stated = str(event.get("message") or "")
        message = stated or "the runtime rejected the command"
        commission_id = session.commission_id
        if refused:
            # What the refused text was to hand over is pending again, and
            # the session is not tried again at once.
            from config.nekopower_settings import WAKE_HELD_RETRY_SECONDS

            session.refused_until = asyncio.get_running_loop().time() + WAKE_HELD_RETRY_SECONDS
            if not self._closed:
                await self._put_back(refused)
        if command in ("steer", "redirect"):
            held = session.held_end
            if held is not None and isinstance(held.get("inputs"), int) and held["inputs"] >= session.sent:
                # The run the refused text was to start never came: the
                # earlier run's end stands after all.
                session.held_end = None
                await self._on_ended(session, held)
            elif command == "steer" and held is None and session.awaiting_prompt and not session.run_ended:
                # The steer that was to wake a session waiting for an answer
                # was refused, so no run started: it is idle again, and an
                # answer kept for the end of that run is handed over now.
                session.run_ended = True
                if session.held_answer is not None:
                    answer, session.held_answer = session.held_answer, None
                    await self._deliver_answer(session, answer)
            return
        if command == "start":
            # The runtime reports a start it could not make here, not by
            # raising from ``start``.
            if session.dsh_refused:
                # dsh's word on the session it did not open. The built-in
                # runtime has the commission by now (``_start``); dsh is
                # left alone for a while, and why is on the record.
                session.dsh_refused = False
                self._runtimes.dsh_refused(message)
                await self._ledger.append_event(
                    commission_id,
                    "runtime_fallback",
                    {"wanted": RUNTIME_DSH, "runtime": RUNTIME_BUILTIN, "reason": message},
                )
                return
            await self._fail(
                commission_id, f"the task agent could not be started: {message}", said="start", detail=stated, free=session.free
            )
            self._keep_unsent(session)
            await self._release(commission_id)
        elif command == "prompt":
            session.untaken_answer = None
            # Refused, so it is not in the transcript: what the user said
            # with it is kept, as when the start itself fails.
            # Counted back above: none taken means the work did not start.
            await self._fail(
                commission_id, message, said="run" if session.sent else "start", detail=stated, free=session.free
            )
            self._keep_unsent(session)
            await self._close_session(session)
        elif command == "close":
            # The session is gone already, for instance with its runtime process.
            if session.handing_back is not None and not self._closed:
                # A copy that was closed to hand its commission back: gone
                # is as good as closed (``_handed_back``).
                await self._handed_back(session)
                return
            if session.handing_over is not None and not self._closed:
                # A leader that was closed to hand its commission over:
                # likewise (``_handed_over``).
                await self._handed_over(session)
                return
            kept, session.held_answer = session.held_answer, None
            unloaded, session.unloaded_answer = session.unloaded_answer, None
            untaken, session.untaken_answer = session.untaken_answer, None
            if not await self._release_and_handoff_closed_answer(
                commission_id, kept=kept, unloaded=unloaded, untaken=untaken
            ):
                if (
                    not self._closed
                    and session.keep_notes
                    and not session.unloaded_for_wait
                    and self._notes.get(commission_id)
                ):
                    self._spawn(self._handoff_preserved_notes(commission_id))

    def _claim_answering_closed(self, commission_id: str) -> Callable[[Any], None]:
        """Claim ``commission_id`` in ``_answering_closed`` with a one-shot ref-counted release handle.

        Uses ``RefCountFence`` on ``_answering_closed_refs`` with an ``on_zero``
        discard from ``_answering_closed`` so an overlapping closed-answer handoff
        (for example, a freshly opened session accepting ``held_answer`` and closing
        before an earlier ``_answer_closed`` call unwinds ``_take_up_again``) neither
        drops the accepted answer nor lets the earlier caller clear the active fence.
        """
        self._answering_closed.add(commission_id)
        return RefCountFence(self._answering_closed_refs).acquire(
            commission_id,
            on_zero=lambda: self._answering_closed.discard(commission_id),
        )

    async def _release_and_handoff_closed_answer(
        self,
        commission_id: str,
        *,
        kept: str | None = None,
        unloaded: tuple[Any, ...] | None = None,
        untaken: str | None = None,
    ) -> bool:
        """Release a closing session slot and hand off any claimed answer with symmetric cleanup.

        Guarantees ``commission_id`` is removed from ``_answering_closed`` even if
        ``_release`` or ``_spawn`` raises or if the spawned handoff task is
        cancelled before entering ``_answer_closed`` / ``_answer_untaken``.
        """
        claimed = (kept is not None or unloaded is not None or untaken is not None) and not self._closed
        # Claimed synchronously before ``_release``, so an answer arriving
        # before it is handed on is refused rather than taking its place.
        release_claim = self._claim_answering_closed(commission_id) if claimed else None
        handoff: asyncio.Task[Any] | None = None
        try:
            await self._release(commission_id)
            if release_claim is None:
                return False
            if kept is not None:
                handoff = self._spawn(
                    self._answer_closed(commission_id, kept, claimed=True, release_claim=release_claim)
                )
            elif unloaded is not None:
                handoff = self._spawn(
                    self._answer_closed(
                        commission_id,
                        unloaded[0],
                        claimed=True,
                        release_claim=release_claim,
                        question_id=unloaded[1],
                        selected=unloaded[2],
                        replied_in_chat=unloaded[3],
                    )
                )
            else:
                handoff = self._spawn(
                    self._answer_untaken(commission_id, str(untaken), release_claim=release_claim)
                )
            handoff.add_done_callback(release_claim)
            return True
        except BaseException:
            if handoff is None and release_claim is not None:
                release_claim()
            raise

    async def _close_session(self, session: _Session) -> None:
        self._graceful_wind_up.pop(session.commission_id, None)
        runtime = self._runtime_of(session)
        if session.closing or runtime is None:
            return
        session.closing = True
        try:
            await runtime.close(session.session_id)
        except BaseException:
            # Not asked for after all: whoever tries again is not turned
            # away as if it were on its way.
            session.closing = False
            raise

    async def _fail(
        self, commission_id: str, reason: str, *, said: str, detail: str = "", free: bool = False,
        start_noted: bool | None = None, stops_seen: int | None = None,
    ) -> None:
        """End a commission as failed for a reason of the host's own.

        ``reason`` is what goes on record, in English. ``said`` says what
        it was: ``quota`` (the task agent's model ran out of quota before a
        task agent was ever at work on it), ``quota_run`` (the same, once
        one was, now or before it was taken up again: part of the work may
        be done), ``start`` (the task agent
        could not start on it: nothing of it was taken), ``hostRestart``
        (what it ran in was restarted under it) or ``run`` (its run
        stopped on an error). A ``start`` or ``run`` whose error says the
        provider refused the model's API key, or that its account has no
        quota or balance left, is told as that (``model_key``,
        ``model_quota``): the user has to fix it, and is shown so in plain
        words; the keyboard-and-mouse and browser switches no longer ask the
        model beforehand, so this is where a wrong key first shows. Not with
        the built-in free key (``free``): there is no key or account of the
        user's to fix then, and the error is told as it came. She is told that,
        in English, as the host tells a model what happened
        (``TASK_AGENT_FAILED_NOTICE``), with ``detail``, the error as it
        came, when there is one; the HUD renders the localized notice via
        ``ui_notice`` (``agent.hudNotice.taskFailed.*``), with English fallback
        ``TASK_AGENT_FAILED_FALLBACK_EN``. Where a commission filed for another
        session's note could not start and never took the note, both say
        besides that the note is tried again by itself and how that is
        stopped (``TASK_AGENT_FAILED_NOTE_AGAIN``). Running out of quota is nothing she
        can do anything about there and then: she is not woken for it and
        nothing is shown (``quiet``), and the frontend has its own notice of
        the quota. A task agent that started the commission is told the
        reason on record: that is not for the user.
        """
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.runtime.model import model_failure_kind

        # (Before the ledger is read: everything may be stopped while that is awaited, and a
        # start that failed before the stop is not noted after it. From whoever calls where
        # it waited for something before this, with no place taken to tell by: ``submit``.)
        if stops_seen is None:
            stops_seen = self._starts_forgotten
        commission = await self._ledger.get(commission_id)
        again = False
        if said == "start" and commission is not None and commission.session_id:
            if start_noted is None:
                # (Not noted by whoever calls: ``_start`` notes it before it awaits anything.)
                live = self._sessions.get(commission_id)
                start_noted = self._start_failed(
                    commission.session_id, live.stops_seen if live is not None else stops_seen
                )
            # Filed for a note, and its session never took the message that brings the note:
            # the note waits again and has another commission filed for it after a pause
            # (``_start_failed``). She and the user are told so, and how to have it stopped.
            # (Not after a stop of everything, which dropped the note.)
            if start_noted and commission.source == "session":
                try:
                    again = await self._ledger.opened_in(commission.id, commission.session_id) is None
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - only what is said of it: the failure is written all the same
                    # Not known whether the note waits again: nothing is said of another try.
                    logger.warning("reading whether a commission filed for a note took it failed", exc_info=True)
        if said in ("start", "run") and detail and not free:
            said = model_failure_kind(detail) or said
        told, shown, ui_notice = reason, None, None
        if commission is not None and commission.parent_id is None:
            error = texts.TASK_AGENT_FAILED_ERROR.format(detail=detail) if detail else ""
            told = (
                texts.TASK_AGENT_FAILED_NOTICE.format(why=texts.TASK_AGENT_FAILED_WHY[said])
                + (texts.TASK_AGENT_FAILED_NOTE_AGAIN if again else "")
                + error
            )
            if said not in _QUIET_FAILURES:
                from config import TASK_ERROR_MAX_TOKENS
                from utils.tokenize import truncate_to_tokens

                words = texts.TASK_AGENT_FAILED_FALLBACK_EN
                hud_detail = truncate_to_tokens(detail, TASK_ERROR_MAX_TOKENS) if detail else ""
                shown = (
                    words[said]
                    + (words["again"] if again else "")
                    + (words["error"].format(detail=hud_detail) if hud_detail else "")
                )
                parts: list[dict[str, Any]] = [
                    {"key": f"agent.hudNotice.taskFailed.{said}", "fallback": words[said]}
                ]
                if again:
                    parts.append({"key": "agent.hudNotice.taskFailed.again", "fallback": words["again"]})
                if hud_detail:
                    parts.append(
                        {
                            "key": "agent.hudNotice.taskFailed.error",
                            "params": {"detail": hud_detail},
                            "fallback": words["error"].format(detail=hud_detail),
                        }
                    )
                ui_notice = {"parts": parts}
        await self._end(
            commission_id,
            "failed",
            reason=reason,
            text=told,
            shown=shown,
            ui_notice=ui_notice,
            quiet=said in _QUIET_FAILURES,
            result_summary=self._summary(told),
        )

    def _start_failed(self, session_id: str, stops_seen: int | None = None) -> bool:
        """Note that a start in a session failed: a commission is not filed at once for the notes that wait for it.

        Returns whether it was noted. ``stops_seen`` is how often
        everything had been stopped when the place of that start was
        taken (``_Session.stops_seen``): where it was stopped again
        since, the start is one of before the stop, which dropped the
        notes and the pauses (``forget_failed_starts``), and is not
        noted. None where that is not known.

        What a wake request brought to a commission that could not start
        is pending again, for whatever its session is at next
        (``_keep_unsent``), and with nothing under way there a commission
        is filed for it (``_file_for_notes``). Whatever kept the first
        from starting keeps that one from it too, as a rule: filed at
        once, each would fail and have the next filed, with a request
        counted against the quota and a report to her every time. So the
        next is filed after a pause that doubles with every start that
        fails in a row (from ``OUTBOX_RETRY_BASE_SECONDS`` up to
        ``WAKE_FAILED_RETRY_MAX_SECONDS``, as for a handing over that
        failed), until the session takes a text (``_on_taken``) or the
        user stops everything (``forget_failed_starts``).
        """
        from config.nekopower_settings import OUTBOX_RETRY_BASE_SECONDS, WAKE_FAILED_RETRY_MAX_SECONDS

        if stops_seen is not None and stops_seen != self._starts_forgotten:
            return False
        failures = self._starts_failed.get(session_id, (0, 0.0))[0] + 1
        pause = min(OUTBOX_RETRY_BASE_SECONDS * (2 ** min(failures - 1, 30)), WAKE_FAILED_RETRY_MAX_SECONDS)
        self._starts_failed[session_id] = (failures, asyncio.get_running_loop().time() + pause)
        logger.warning(
            "a start in session %s failed (%d in a row); a commission is filed for what waits for it in %.0f s at the earliest",
            session_id, failures, pause,
        )
        return True

    def forget_failed_starts(self) -> None:
        """Forget the starts that failed in sessions: what next waits for one has a commission filed for it without a pause.

        For a stop of everything (``NekoPowerHost.stopping_everything``).
        The user is told that it drops a note that is tried again and
        again; whatever is written to that session after it is new, and
        is neither kept waiting out a pause that had grown to an hour
        nor counted on from the failures before the stop. A start that
        was under way when everything was stopped, and fails after it,
        is not noted either (``_start_failed``).
        """
        self._starts_forgotten += 1
        self._starts_failed.clear()

    def _wait_after_failed_starts(self, session_id: str) -> float:
        """Return how long a commission is not yet filed for a session's notes after starts that failed in it; 0 when it may be."""
        failed = self._starts_failed.get(session_id)
        if failed is None:
            return 0.0
        return max(failed[1] - asyncio.get_running_loop().time(), 0.0)

    async def _collect_report_media_artifacts(
        self,
        commission: Commission,
        *,
        text: str,
        explicit_paths: Sequence[str] = (),
        extra_allowed_roots: Sequence[str] = (),
        ephemeral_roots: Sequence[str] = (),
    ) -> tuple[list[dict[str, Any]], str]:
        """Collect validated local image artifacts for a finished commission report."""
        explicit = [str(item).strip() for item in explicit_paths if isinstance(item, str) and item.strip()]
        if not explicit and "![" not in (text or ""):
            return [], ""
        from pathlib import Path

        from nekopower.host.media_artifacts import acollect_media_artifacts

        async def _best_effort_ledger_read(label: str, reader: Callable[[], Awaitable[Any]]) -> Any:
            for attempt in range(2):
                try:
                    return await reader()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - best-effort root lookup; fall back to commission paths
                    if attempt == 0:
                        await asyncio.sleep(0.05)
                        continue
                    logger.warning(
                        "reading %s for commission %s media artifacts failed; continuing with fallback roots",
                        label,
                        commission.id,
                        exc_info=True,
                    )
            return None

        try:
            roots: list[Path] = []
            ephemeral: list[Path] = [Path(item) for item in ephemeral_roots if isinstance(item, str) and item.strip()]
            durable_outputs: Path | None = None
            has_session_dir = False
            has_workdir = False
            if commission.session_dir:
                durable_outputs = Path(commission.session_dir) / "outputs"
                roots.append(durable_outputs)
                has_session_dir = True
            if commission.workdir:
                roots.append(Path(commission.workdir))
                has_workdir = True
            if commission.session_id:
                kept_session = await _best_effort_ledger_read(
                    "session", lambda: self._ledger.get_session(commission.session_id)
                )
                if kept_session is not None:
                    if kept_session.session_dir:
                        sess_outputs = Path(kept_session.session_dir) / "outputs"
                        if durable_outputs is None:
                            durable_outputs = sess_outputs
                        roots.append(sess_outputs)
                        has_session_dir = True
                    if kept_session.workdir:
                        roots.append(Path(kept_session.workdir))
                        has_workdir = True

            for item in extra_allowed_roots:
                if isinstance(item, str) and item.strip():
                    roots.append(Path(item))

            tree_of = getattr(self, "_tree_of", None)
            if isinstance(tree_of, dict):
                tree_id = tree_of.get(commission.id)
                if tree_id:
                    row = await _best_effort_ledger_read("tree", lambda: self._ledger.get_tree(tree_id))
                    if row is not None:
                        # Authorize only the project's workdir inside the worktree (never the whole
                        # repository root ``row.path``, which may hold unrelated sibling directories).
                        # Keep both paths in ``ephemeral`` so authorized worktree artifacts are staged.
                        if row.workdir:
                            roots.append(Path(row.workdir))
                            ephemeral.append(Path(row.workdir))
                        if row.path:
                            ephemeral.append(Path(row.path))

            if not has_session_dir or not has_workdir:
                def _host_fallback_roots() -> tuple[Path | None, list[Path]]:
                    extra: list[Path] = []
                    fallback_outputs: Path | None = None
                    with contextlib.suppress(ValueError):
                        # Invalid commission/project path tokens: skip derived fallback roots.
                        if not has_session_dir:
                            fallback_outputs = self._paths.session_dir(commission.id, commission.project) / "outputs"
                            extra.append(fallback_outputs)
                        if not has_workdir:
                            extra.append(self._paths.work_dir(commission.id, commission.project))
                    return fallback_outputs, extra

                fallback_outputs, fallback_extra = await asyncio.to_thread(_host_fallback_roots)
                if durable_outputs is None:
                    durable_outputs = fallback_outputs
                roots.extend(fallback_extra)

            stage_dir = (durable_outputs / ".report_media") if durable_outputs is not None else None
            collected = await acollect_media_artifacts(
                explicit_paths=explicit,
                text=text,
                allowed_roots=roots,
                ephemeral_roots=ephemeral,
                stage_dir=stage_dir,
                stage_root=durable_outputs,
            )
            return collected.to_payload_list(), collected.output_hint
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - media collection must never abort terminal status + text report
            logger.warning(
                "collecting report media artifacts for commission %s failed; continuing without media",
                commission.id,
                exc_info=True,
            )
            return [], ""

    async def _end(
        self,
        commission_id: str,
        target: str,
        *,
        reason: str,
        text: str,
        shown: str | None = None,
        ui_notice: dict[str, Any] | None = None,
        quiet: bool = False,
        report_cancelled: bool = False,
        suggested_delivery: Any = None,
        report_artifacts: Sequence[str] = (),
        report_allowed_roots: Sequence[str] = (),
        ephemeral_roots: Sequence[str] = (),
        has_diff: bool = False,
        landed_files_count: int = 0,
        highlights: Sequence[str] = (),
        preserve_archive_full_result: bool = False,
        unless: Callable[[], bool] | None = None,
        hold: bool = False,
        **values: Any,
    ) -> bool:
        """Move a commission to a final status and tell whoever commissioned it.

        A report to her is stored in the same transaction as the status
        change, so a crash in between cannot leave a finished commission
        that is never reported. A parent task agent is told after the change.
        ``text`` is what she, or the parent, is told; ``shown``, what the
        HUD shows instead, when that differs. ``quiet``: she is not woken
        for it but told later (passive: with the user's next turn in a text
        chat, at the next session swap in a voice chat), and nothing is
        shown.
        Returns whether the change was made.

        ``unless`` is asked once the commission is read, which may take a
        while (it is asked again where it cannot be read): where it says
        so, nothing is changed. For the end of a run that leaves its
        commission done, which is not to end it under a run that began in
        that while.

        ``hold``: from that look until the change is written, what is said
        to the commission waits (``_nothing_more_said``), and goes by how
        it stands then. Said in between and sent on, it would start a run
        that the end closes. A landing's own ends are within its hold
        already and are not given one; held again within it, it is let go
        once both are through.
        """
        # Asked again where it cannot be read this moment: given up on at
        # once, a run that is over would leave its commission at work.
        commission = await self._looked(lambda: self._ledger.get(commission_id))
        if commission is None:
            return False
        if unless is not None and unless():
            return False
        report = None
        media_artifacts: list[dict[str, Any]] = []
        output_hint = ""
        if target != "cancelled" and (text or report_artifacts):
            from config.nekopower_settings import TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS

            try:
                async with asyncio.timeout(TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS):
                    media_artifacts, output_hint = await self._collect_report_media_artifacts(
                        commission,
                        text=text,
                        explicit_paths=report_artifacts,
                        extra_allowed_roots=report_allowed_roots,
                        ephemeral_roots=ephemeral_roots,
                    )
            except TimeoutError:
                logger.warning(
                    "collecting report media artifacts for commission %s timed out after %.1fs; continuing without media",
                    commission_id,
                    TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS,
                )
                media_artifacts, output_hint = [], ""
        if commission.parent_id is None and (target != "cancelled" or report_cancelled):
            # A stop normally has a caller's report. A PR closing on GitHub has none.
            # The commission's own setting decides; the task agent's wish is the fallback.
            # One that nobody dispatched (it was filed for a note from
            # another session) is told with her next turn unless its task
            # agent asks otherwise: nobody is waiting to hear of it.
            unasked = "passive" if commission.source == "session" else "proactive"
            delivery = commission.delivery or (
                suggested_delivery if suggested_delivery in ("proactive", "passive", "silent") else unasked
            )
            if quiet and delivery != "silent":
                delivery = "passive"
            report_media = None if (quiet or delivery == "silent") else (media_artifacts or None)
            report_output_hint = "" if (quiet or delivery == "silent") else output_hint
            archive_has_plan = False
            archive_has_diff = bool(has_diff)
            try:
                existing_archive = await self._ledger.get_commission_archive(commission_id)
                if existing_archive is not None:
                    archive_has_plan = bool(existing_archive.plan_copy)
                    archive_has_diff = archive_has_diff or bool(existing_archive.diff_relpath)
            except Exception:  # noqa: BLE001 - best-effort archive hint
                pass
            if unless is not None and unless():
                return False
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_TASK_AGENT,
                success=target == "done",
                summary=text,
                shown=shown,
                ui_notice=ui_notice,
                detail=text,
                error_message=text if target == "failed" else "",
                status=_STATUS_TO_REPORT.get(target, target),
                source_kind="task_agent",
                source_name=commission.title,
                delivery_mode=delivery,
                visibility=[] if quiet else None,
                media_artifacts=report_media,
                output_hint=report_output_hint,
                highlights=list(highlights) if highlights else None,
                has_diff=archive_has_diff,
                has_plan=archive_has_plan,
                landed_files_count=landed_files_count,
            )
        elif unless is not None and unless():
            return False
        # Capture external taint before transition notifies _on_commission_change
        # (which clears the child's own commission-level taint entry on done/cancelled).
        child_tainted = commission_id in self._tainted_commissions or bool(
            commission.session_id and commission.session_id in self._tainted_sessions
        )
        # (Nothing is awaited between ``unless`` and here.)
        # Preservation of an existing archived full_result is enforced atomically
        # inside Ledger.transition's SQLite transaction via preserve_archive_full_result.
        with self._nothing_more_said(commission_id) if hold else contextlib.nullcontext():
            moved = await self._reporter.transition(
                commission_id,
                target,
                reason=reason,
                report=report,
                archive_full_result=text if text else None,
                archive_artifacts=media_artifacts or None,
                preserve_archive_full_result=preserve_archive_full_result,
                **values,
            )
        if not moved.applied or moved.commission is None:
            return False
        if moved.commission.parent_id is not None:
            await self._tell_parent(
                moved.commission, _STATUS_TO_REPORT.get(target, target), text, child_tainted=child_tainted
            )
        return True

    async def _tell_parent(
        self, commission: Commission, status: str, text: str, *, child_tainted: bool = False
    ) -> None:
        from pathlib import Path
        import secrets

        from config.nekopower_settings import TASK_AGENT_CHILD_RESULT_MAX_TOKENS
        from config.prompts import prompts_nekopower as runtime_texts
        from config.prompts import prompts_nekopower_sessions as words
        from nekopower.runtime.tools.base import SpillStore
        from utils.tokenize import count_tokens, truncate_to_tokens

        parent_id = str(commission.parent_id)
        if self._heard_of_inspection(commission, status, text):
            # An inspector the host started before a landing: the host acts
            # on what it found (``tree_work.py``), and nobody is told as such.
            return

        # (A task agent says nothing to the one that started it before this: it has no tool
        # to, so what it hands back is never something that one was sent already.)
        raw_text = str(text or "")

        async def _format_child_body(empty_placeholder: str) -> str:
            body = raw_text
            if not body.strip():
                return empty_placeholder
            if count_tokens(body) > TASK_AGENT_CHILD_RESULT_MAX_TOKENS:
                saved_path: str | None = None
                # Spill into the PARENT session's outputs/ directory so the parent
                # can read it without hitting an outside_read permission prompt.
                # Skip disk spill for ``ask`` answers whose delivery still awaits
                # ``receive_answer`` authorization so refused text never lands in
                # the parent's readable outputs directory.
                pdir: str | None = None
                if commission.source != "ask":
                    try:
                        parent_commission = await self._ledger.get(parent_id)
                        if parent_commission is not None and parent_commission.session_id:
                            kept_parent = await self._ledger.get_session(parent_commission.session_id)
                            pdir = kept_parent.session_dir if kept_parent is not None else None
                    except Exception:  # noqa: BLE001 - best-effort spill
                        pdir = None
                if pdir:
                    def _spill_child() -> str | None:
                        root = Path(pdir)
                        if not root.is_dir():
                            return None
                        saved = SpillStore(root / "outputs").save(
                            f"child-{commission.name or commission.id}", body
                        )
                        return str(saved) if saved is not None else None

                    try:
                        saved_path = await asyncio.to_thread(_spill_child)
                    except OSError:
                        logger.warning(
                            "task agent %s: saving oversized child output failed; delivering truncated text",
                            commission.id,
                            exc_info=True,
                        )
                        saved_path = None
                if saved_path is not None:
                    total_bytes = len(body.encode("utf-8", errors="replace"))
                    sample = runtime_texts.spill_notice(total_bytes, saved_path)
                    head_budget = max(64, TASK_AGENT_CHILD_RESULT_MAX_TOKENS - count_tokens(sample) - 8)
                    kept_head = truncate_to_tokens(body, head_budget)
                    omitted = max(0, total_bytes - len(kept_head.encode("utf-8", errors="replace")))
                    body = f"{kept_head}\n\n{runtime_texts.spill_notice(omitted, saved_path)}"
                else:
                    body = truncate_to_tokens(body, TASK_AGENT_CHILD_RESULT_MAX_TOKENS)
            if status in ("failed", "cancelled"):
                body = (
                    f"[WARNING: this child task agent ended as {status} and did NOT finish; "
                    f"any output below is PARTIAL and unverified.]\n{body}"
                )
            return body

        # What another task agent wrote, like a note from another session:
        # the host says whose it is, and frames it so that nothing in it
        # reads as words of the host or of the user.
        nonce = secrets.token_hex(8)
        # Brought to one that stands at a question it put to the user with a report, it is
        # told that this is no answer to that: it gets a turn by it all the same.
        asks = self._sessions.get(parent_id)
        waits = words.NOT_THE_USERS_ANSWER if asks is not None and asks.awaiting_prompt else ""
        if commission.source == "ask":
            # The answer of a copy of another session: named by that session,
            # and handed on as no word of the user's, whichever way it goes
            # (sent at once, kept for when the asker is started, or taking
            # it up again). Carry taint directly on the envelope so queued or
            # resumed answers never lose it under backlog.
            asked_name, asked_from_dialogue = await self._asked_source(commission)
            answer_env = _Unsaid(
                words.frame(
                    words.ASK_ANSWER_FRAME.format(name=asked_name, status=status, nonce=nonce)
                    + waits,
                    await _format_child_body(words.ASK_ANSWER_NOTHING),
                    nonce,
                ),
                parent_id,
            )
            if child_tainted:
                answer_env.tainted = True  # type: ignore[attr-defined]
            if asked_from_dialogue:
                answer_env.from_dialogue = True  # type: ignore[attr-defined]
            message: str = answer_env
        else:
            message = words.frame(
                words.CHILD_RESULT_FRAME.format(name=commission.name or commission.id, status=status, nonce=nonce)
                + waits,
                await _format_child_body(words.CHILD_RESULT_NOTHING),
                nonce,
            )
        try:
            # Asked again a few times where it cannot be read this moment.
            stands = await self._looked(
                lambda: self._ledger.get(parent_id), what="for whether the parent of a task agent is over"
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - handed on as ever where it cannot be told
            # Not known to be over: handed on. Held back, the result of one
            # that is at work would be lost, which is worse than a turn of
            # one that is over, which the close of its session cuts short.
            stands = None
        if stands is not None and stands.status in ENDED_STATUSES:
            # Over (stopped, or its run ended done, failed or blocked): its
            # session is about to be closed, if it is not yet, the task
            # agents it started are stopped, and nothing waits for the
            # result any more. Steered in, it would start a turn of a
            # commission that is over. (Nothing is awaited from here to
            # where it would be handed on.)
            return
        if parent_id in self._landing_ends:
            # A landing is putting the parent down as done this moment: looked at again once
            # that is written, as what the user says to it is (``tell``).
            await self._landing_end_written(parent_id)
            await self._tell_parent(commission, status, text, child_tainted=child_tainted)
            return
        propagate_direct = child_tainted and commission.source != "ask"
        if isinstance(message, _Unsaid):
            outbound: str = message
        else:
            outbound = self._TaintedNote(message) if propagate_direct else _NonHumanNote(message)
        parent = self._sessions.get(parent_id)
        if parent is None:
            await self._wake_closed_parent(parent_id, outbound)
            return
        if not parent.ready:
            # Its session is being started (taken up again by an earlier
            # result, say): this one follows its first work, keeping its
            # taint bound to the message until the runtime accepts delivery.
            self._notes.setdefault(parent_id, []).append(outbound)
            return
        runtime = self._runtime_of(parent)
        if runtime is None:
            return
        # Before the parent's next model request, so a parent that waits for
        # its task agents sees the result as soon as it looks; an idle parent is
        # started by it. Child results are never human user input (human=False).
        if not await self._send_text(runtime, parent, "steer", outbound, human=False):
            await self._wake_closed_parent(parent_id, outbound)

    async def _wake_closed_parent(self, parent_id: str, message: str) -> bool:
        """Take up again a working parent whose idle session was closed, a child's result its next work.

        A parent that ended its run while its task agents worked is idle, and an
        idle runtime closes idle sessions after a while. The result then
        queues it to be started again where its transcript ends.
        """
        return await self._wake_working(
            parent_id, message, reason="its idle session was closed; a result takes it up again", human=False
        )

    async def _wake_working(
        self, parent_id: str, message: str, *, reason: str, handed: bool = False, human: bool = True
    ) -> bool:
        """Take up again a commission that is ``working`` with no session open in a runtime, ``message`` its next work.

        Not one its leader is handing over (``_said_while_handed``), but
        for what hands it over itself (``handed``): until it is the other
        task agent's, whatever else would take it up would start it where
        it was. What a wake brings then waits, as below; anything else
        (what a task agent it started hands back, an answer sent anew) is
        kept with what the user said meanwhile, and goes to the other
        task agent after the leader's brief.

        Such a commission waits for something: for task agents it started
        (``_wake_closed_parent``), or, resting, for what it asked to be
        woken for (``hand_over``). It is queued and started where its
        transcript ends, as soon as a place and its session are free.
        Returns whether the message is on its way to it: handed over, or
        going along with the work it is about to be given.
        """
        def _propagate_found_taint() -> None:
            if isinstance(message, _Found) and parent_id in self._tainted_commissions:
                target_sid = self._session_of.get(parent_id)
                if target_sid:
                    self._mark_tainted(parent_id, session_id=target_sid)

        if not human and not isinstance(message, (_Handed, _Unsaid, _Found, _NonHumanNote)):
            message = _NonHumanNote(message)

        if parent_id in self._said_while_handed and not handed:
            if isinstance(message, _Handed):
                return False
            self._said_while_handed[parent_id].append(message)
            _propagate_found_taint()
            return True
        while not self._closed:
            current = self._sessions.get(parent_id)
            starting = parent_id in self._taking_up and (current is None or not current.ready and not current.closing)
            if parent_id in self._queue or parent_id in self._requeueing or starting:
                # Already on its way back: this result goes along with it.
                self._notes.setdefault(parent_id, []).append(message)
                _propagate_found_taint()
                return True
            parent = await self._ledger.get(parent_id)
            if parent is None or parent.route != "task_agent" or parent.status != "working":
                return False
            if not await self._know_session(parent_id):
                return False
            session = self._sessions.get(parent_id)
            woken = isinstance(message, _Handed)
            if woken and not self._is_switched_on():
                # What a wake brings starts no work with NekoPower switched off
                # (switched off while this was awaited): it waits (``hand_over``).
                return False
            closing_answer = isinstance(message, _Unsaid) and session is not None and session.closing
            if session is not None and session.ready and not closing_answer and self._runtime_of(session) is not None:
                if woken and (session.awaiting_prompt or (session.question is not None and not session.question.done())):
                    # It came back while the ledger was read, and came to wait
                    # for its user: what a wake brings waits until that is
                    # settled, as it does in ``hand_over``, and does not set it
                    # to work with its question open.
                    return False
                # It came back, and was given its work, while the ledger was read.
                msg_human = human and not isinstance(message, (_Handed, _Unsaid, _Found, _NonHumanNote))
                if await self._send_text(self._runtime_of(session), session, "steer", message, human=msg_human):
                    _propagate_found_taint()
                    return True
                # Its run or runtime changed during admission. Look up the owner again.
                continue
            break
        else:
            return False
        if (session is not None and not closing_answer) or parent_id in self._queue or parent_id in self._requeueing:
            # It is on its way back: this goes along with its work.
            self._notes.setdefault(parent_id, []).append(message)
            _propagate_found_taint()
            return True
        with ActiveSetFence(self._requeueing).hold(parent_id):
            moved = await self._ledger.transition(parent_id, "queued", reason=reason)
        if not moved.applied:
            # Not queued after all (it was stopped meanwhile, say).
            self._settle_hold_of(parent_id)
            return False
        if self._closed:
            await self._ledger.transition(parent_id, "failed", reason=_SHUT_DOWN_REASON)
            return False
        self._resume[parent_id] = message
        _propagate_found_taint()
        if parent_id not in self._queue:
            self._queue.append(parent_id)
        if len(self._sessions) < self.limit:
            self._spawn(self._start_next())
        return True

    # -- driving ----------------------------------------------------------

    async def interrupt(self, commission_id: str, reason: str) -> None:
        """Fail a commission that is at work because its runtime is restarted, and let its session go.

        ``reason`` goes on record. As when the process it ran in went away:
        what was said is kept, and it goes on from there once the user says
        something to it.
        """
        await self._fail(commission_id, reason, said="hostRestart")
        await self._end_what_it_started(commission_id)
        session = self._sessions.get(commission_id)
        if session is not None:
            await self._close_session(session)

    async def interrupt_runs_in(self, runtime_name: str, reason: str) -> None:
        """``interrupt`` the commissions whose session is in a run in a runtime, which is about to be ended.

        Also one that waits for the user's answer to a question asked in the
        middle of its run (whether it may run a command, say): that run is
        what the answer would go to. Not those that wait with no run under
        way, for an answer to what they reported, a time or a task agent
        they started: they are taken up again when it comes, as after their
        runtime was idle for long.
        """
        for session in list(self._sessions.values()):
            if session.runtime_name != runtime_name or session.idle:
                continue
            # One that cannot be ended keeps neither the others nor the runtime from it.
            try:
                commission = await self._ledger.get(session.commission_id)
                waits_in_run = session.question is not None
                if commission is not None and (
                    commission.status == "working" or (commission.status == "waiting_user" and waits_in_run)
                ):
                    await self.interrupt(session.commission_id, reason)
            except Exception:  # noqa: BLE001 - its session is closed with the runtime all the same
                logger.warning("interrupting commission %s failed", session.commission_id, exc_info=True)

    async def abort(self, commission_id: str) -> None:
        """Stop a commission's task agent, and the task agents it started.

        The caller has set the commission ``cancelled`` already. Calling
        this again for it does nothing more than closing what is still open
        of it: one whose closing failed at the stop is closed then. So are
        the task agents it started that were stopped already (with it, or
        before it): one whose own closing failed is closed this way too.

        One of those that cannot be stopped or closed does not keep the
        others, nor this commission's own session, from being ended: the
        first failure is raised once the rest is done.
        """
        failed: Exception | None = None
        try:
            children = await self._ledger.select(parent_id=commission_id, statuses=_STOPPABLE_CHILD_STATUSES)
        except Exception as exc:  # noqa: BLE001 - raised once this one is ended
            logger.warning("finding what commission %s started failed", commission_id, exc_info=True)
            children, failed = [], exc
        for child in children:
            try:
                if child.status != "cancelled":
                    # Not closed unless its stop is written: closing is for a stopped one.
                    moved = await self._ledger.transition(child.id, "cancelled", reason="its parent was stopped")
                    if not moved.applied and (moved.commission is None or moved.commission.status != "cancelled"):
                        # It ended meanwhile, some other way: its session is its own.
                        continue
                # One stopped already is closed again with nothing written: a
                # ledger that cannot be written to does not keep it open.
                await self.abort(child.id)
            except Exception as exc:  # noqa: BLE001 - raised once the rest is ended
                logger.warning("stopping commission %s with its parent failed", child.id, exc_info=True)
                if failed is None:
                    failed = exc
        try:
            await self._abort_own(commission_id)
        except Exception:
            if failed is None:
                raise
            logger.warning("closing stopped commission %s failed", commission_id, exc_info=True)
        if failed is not None:
            raise failed

    async def _abort_own(self, commission_id: str) -> None:
        """``abort`` for the commission itself, once the task agents it started are seen to."""
        if commission_id in self._queue:
            self._queue.remove(commission_id)
        self._queued_wanted.pop(commission_id, None)
        self._queued_ready.pop(commission_id, None)
        self._deferred_queued.discard(commission_id)
        # Asked whether another member is to do it: nobody answers that any more.
        self._withdraw_beside(commission_id, "stopped")
        if commission_id in self._settling_for_queue:
            # On its way into the queue: it is not put there.
            self._stopped_while_settling.add(commission_id)
        self._notes.pop(commission_id, None)
        self._carried.pop(commission_id, None)
        self._resume.pop(commission_id, None)
        self._prepaid_starts.discard(commission_id)
        session = self._sessions.get(commission_id)
        if session is None:
            # Stopped before it had a place: what was kept of the main
            # dialogue for its opening message is of no use any more.
            self._excerpts.pop(commission_id, None)
            # It may have held its session without a place in a runtime (it
            # waited for an answer, or for a place to be taken up again at):
            # no runtime session ends, so the hold is looked at here.
            self._settle_hold_of(commission_id)
            return
        if session.question is not None and not session.question.done():
            session.question.cancel()
        # Closing stops the run, kills its background jobs and frees the place.
        await self._close_session(session)

    async def tell(
        self,
        commission_id: str,
        text: str,
        *,
        still_wanted: Callable[[], bool] | None = None,
        recorded: bool = False,
        human: bool = True,
        allow_queue: bool = True,
    ) -> bool:
        """Pass a sentence on to a commission's task agent. Returns whether it was delivered.

        ``recorded``: it is on record as said already (it was being
        passed on as the commission came to be stuck, and takes it up
        again now), and is not put on record a second time.

        ``still_wanted``, when given, is asked before a commission that is
        blocked or failed is taken up again, after whatever that had to
        wait for and up to where it is given its work: False (everything
        was stopped meanwhile, or NekoPower switched off) leaves it as it
        is. Where its status was written just then, behind the back of the
        stop, it is stopped instead. With ``allow_queue=False``, a wake that
        cannot take up an ended commission immediately is left to its caller to retry.
        """
        if self._closed:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent" or self._closed:
            return False
        if not allow_queue and commission.status not in ("blocked", "failed"):
            return False
        outbound = (
            text
            if human or isinstance(text, (_Handed, _Unsaid, _Found, _NonHumanNote))
            else _NonHumanNote(text)
        )
        is_human_msg = human and not isinstance(outbound, (_Handed, _Unsaid, _Found, _NonHumanNote))

        def _told_payload(**extra: Any) -> dict[str, Any]:
            body: dict[str, Any] = {"text": text, **extra}
            if not is_human_msg:
                body["human"] = False
            return body

        session = self._sessions.get(commission_id)
        if commission_id in self._said_while_handed:
            # Its leader is handing it over: said to the task agent it goes
            # to, once it is queued for that one (``_handed_over``). The
            # leader's session is being closed, and the other one sees
            # nothing of it.
            self._said_while_handed[commission_id].append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if session is not None and self._runtime_of(session) is not None and session.awaiting_prompt:
            if human:
                return await self.answer(commission_id, text, replied_in_chat=True)
            # Non-human inter-agent messages must never answer a user prompt;
            # queue them so they are steered once the user answers and work resumes.
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if commission_id in self._asking_beside and commission.status == "waiting_user":
            # Not started yet, the user being asked whether another member is to do it: this
            # is no answer to that (which is a choice), and goes along with the work when it
            # is given, as what is said to any commission that is queued. (Only while it
            # waits so: one stopped a moment ago, whose question is still being taken back,
            # is over, and takes nothing.)
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if session is None and commission.status == "waiting_user":
            # Its session was closed while it waited (an idle runtime exits).
            if human:
                return await self.answer(commission_id, text, replied_in_chat=True)
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if commission.status in ("blocked", "failed"):
            if await self._ledger.awaits_project_pr(commission_id):
                return False
            # Take it up again where its transcript ends: unless its session
            # has ended (a session of one commission, over for long), which
            # nothing is given to any more. What was said is then work of
            # its own, as for a commission that was done.
            # (Asked of the session it would be taken up in, which for one that ended in a copy
            # it was carried on in is the session the copy was made of, ``_back_from_copy``; and
            # of that one's task agent, which may have been dismissed: ``Ledger.goes_on_in``.)
            if commission.session_id and not await self._ledger.goes_on_in(
                commission.session_id, out_of_copy=_carried_on(commission)
            ):
                return False
            if still_wanted is not None and not still_wanted():
                return False
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # A taking up that was called off (everything was stopped
                # after it began) gives up once it gets to look, and takes
                # back what it was to bring: this is said once that is
                # through, and brings that itself (``_back_from_copy``).
                await asyncio.wait([called_off])
                return await self.tell(
                    commission_id, outbound, still_wanted=still_wanted, recorded=recorded, human=human,
                    allow_queue=allow_queue,
                )
            # One that ended in a copy carried it on in is taken up in the
            # session itself, told what came of it in the copy.
            from_copy = await self._back_from_copy(commission)
            if still_wanted is not None and not still_wanted():
                return False
            if not recorded:
                await self._ledger.append_event(commission_id, "told", _told_payload(resumed=True))
            # Should it open a session with nothing said in it (its start
            # failed before, or what was said was removed, being old), it is
            # handed what was said in the main dialogue just before this:
            # what was kept when it was first handed over went when it ended.
            # (Or is still there, when its start failed and it is taken up
            # before that was let go of: this round is about what is said
            # now, so that takes its place.) Read here, and kept only if
            # this call is the one that starts or queues the round: one
            # that joins a round under way adds its words to it, and the
            # round keeps what was said before it began.
            fresh = self._said_before(commission)
            taken = await self._take_up_again(
                commission_id, outbound, still_wanted=still_wanted, excerpt=fresh, from_copy=from_copy,
                allow_queue=allow_queue,
            )
            if not taken and fresh and self._excerpts.get(commission_id) is fresh:
                del self._excerpts[commission_id]
            if not taken and from_copy:
                left = [item for item in self._notes.get(commission_id, []) if not any(item is piece for piece in from_copy)]
                if left:
                    self._notes[commission_id] = left
                else:
                    self._notes.pop(commission_id, None)
            return taken
        if session is None and commission.resting:
            # It rests, waiting for something it asked to be woken for: the
            # user's words wake it instead, and are its next work. It is
            # under way all along, so a stop of everything finds it; what is
            # asked here is whether that stop came before this sentence did.
            if still_wanted is not None and not still_wanted():
                return False
            await self._ledger.append_event(commission_id, "told", _told_payload(resumed=True))
            return await self._wake_working(commission_id, outbound, reason=_WOKEN_REASON, human=human)
        if commission.status == "queued" or (session is not None and not session.ready and not session.closing):
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # What is queueing it, or setting it up, was called off and
                # ends the commission once it looks: this sentence, said
                # after that, is not added to what goes down with it.
                await asyncio.wait([called_off])
                return await self.tell(commission_id, outbound, still_wanted=still_wanted, human=human)
            # Not started yet, or its session not yet given its work: it goes
            # along with the work when that is given.
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if session is not None and self._runtime_of(session) is not None:
            if session.closing or commission.status not in ("working", "waiting_user"):
                return False
            if commission_id in self._landing_ends:
                # What it changed is landed (or its run is over, ``_end``'s ``hold``), and it is being
                # put down as done this moment: whether more was said to it was looked at just before
                # (``_landed_or_not``, ``unless``), and steered
                # in now this would start a run of a commission that is done. Said to it as it
                # stands once that is written (done, this is work of its own).
                await self._landing_end_written(commission_id)
                return await self.tell(commission_id, outbound, still_wanted=still_wanted, human=human)
            await self._ledger.append_event(commission_id, "told", _told_payload())
            if commission_id in self._said_while_handed:
                # Its leader handed it over while that was written.
                self._said_while_handed[commission_id].append(outbound)
                return True
            # A landing may be writing how it ends this moment (as above), or the commission may
            # have come to an end while that was put on record, its session not yet on its way
            # out: gone by how it stands now, with nothing awaited between this look and the text
            # being sent.
            await self._landing_end_written(commission_id)
            stands = session.stands
            if stands is not None and stands.status in ("blocked", "failed"):
                # Stuck meanwhile (what it changed was left for the user, say): taken up again
                # with this, as what is said to any that is stuck. It is on record already.
                return await self.tell(
                    commission_id, outbound, still_wanted=still_wanted, recorded=True, human=human
                )
            if stands is not None and stands.status in ENDED_STATUSES:
                # Over: steered in, it would start a run in a session that is about to be closed.
                return False
            if self._sessions.get(commission_id) is not session:
                moved = await self._ledger.get(commission_id)
                if moved is not None and moved.handed_by and moved.session_id != session.session_id:
                    # Its leader handed it over while that was written, and it waits for the other
                    # task agent or is at work there: said where it is now. (Only then: a session
                    # that went for another reason is told as it was before.)
                    return await self._wake_working(commission_id, outbound, reason=_WOKEN_REASON, human=human)
            elif session.closing:
                # Still the commission's, and on its way out meanwhile (closed to rest, say): what
                # is steered in now is lost with it.
                return False
            await self._send_text(self._runtime_of(session), session, "steer", outbound, human=human)
            return True
        return False

    async def _back_from_copy(self, commission: Commission) -> "list[str] | None":
        """Put a commission that ended stuck in a copy it was carried on in on record as the session itself's.

        A copy is not gone on in once its commission ended
        (``_carry_on_in_copy``): taken up again, the commission is the
        session's. Returns what the session is told of it, ahead of
        the words that take it up: what came of it in the copy, then what
        the user said to it and answered there, none of which is above in
        the session. None for any other commission. Told so as long as the
        session itself has not opened it: also where the first taking up
        was called off after it was moved (``back_from_copy``).
        """
        import secrets

        from config.nekopower_settings import TASK_AGENT_FORK_FINDINGS_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts.prompts_nekopower_sessions import frame
        from utils.tokenize import truncate_to_tokens

        if not commission.session_id or not _carried_on(commission):
            return None
        place = await self._ledger.get_session(commission.session_id)
        if place is not None and place.kind == "fork" and place.forked_from and await self._ledger.carried_on_in(place.id):
            copy_id, main = place.id, str(place.forked_from)
            moved_at = await self._ledger.append_event(commission.id, "back_from_copy", {"copy": copy_id, "to": main})
            await self._ledger.update(commission.id, session_id=main)
            if copy_id in self._tainted_sessions or commission.id in self._tainted_commissions:
                self._mark_tainted(commission.id, session_id=main)
        else:
            # Moved before, and not opened in the session itself since (its
            # taking up was called off then): told now what it was to be told.
            # A closing copy session still in ``_sessions`` is not a taking-up
            # in ``main``; only work in hand for ``main`` itself already brings it.
            main = commission.session_id
            if self._in_hand_for(commission.id, main) and self._under_way.get(commission.id) is None:
                # Being taken up by what was said just before this, which
                # brings it: this goes along as more of what is said.
                return None
            moved = await self._last_back_from_copy(commission.id, main)
            if moved is None or await self._ledger.opened_in(commission.id, main) is not None:
                return None
            copy_id, moved_at = moved
        self._session_of[commission.id] = main
        # What was said to it before it was moved: not what was said to a
        # taking up that was called off after (it is said again, if at all).
        said_there = await self._told_in_copy(commission.id, before=moved_at)
        nonce = secrets.token_hex(8)
        found = _Found(
            frame(
                texts.TASK_AGENT_TAKEN_UP_FROM_COPY.format(status=commission.status, session=copy_id[:8], nonce=nonce),
                truncate_to_tokens(
                    " ".join((commission.result_summary or commission.status_reason or "").split()),
                    TASK_AGENT_FORK_FINDINGS_MAX_TOKENS,
                )
                or texts.TASK_AGENT_FORK_FOUND_NOTHING,
                nonce,
            )
        )
        return [found, *said_there]

    async def _last_back_from_copy(self, commission_id: str, main: str) -> tuple[str, int] | None:
        """Return the copy a commission was last moved out of to the session itself (``back_from_copy``), and that event's number; None for none."""
        if not await self._ledger.has_event(commission_id, "back_from_copy"):
            return None
        found: tuple[str, int] | None = None
        after = 0
        while True:
            page = await self._ledger.events(commission_id, after=after)
            for event in page:
                if event.type == "back_from_copy" and event.payload.get("to") == main and event.payload.get("copy"):
                    found = (str(event.payload["copy"]), event.seq)
            if not page:
                return found
            after = page[-1].seq

    async def _take_up_again(
        self,
        commission_id: str,
        text: str,
        *,
        still_wanted: Callable[[], bool] | None = None,
        same_round: bool = False,
        excerpt: list[Any] | None = None,
        from_copy: list[str] | None = None,
        allow_queue: bool = True,
    ) -> bool:
        """Start a commission's task agent again where its transcript ends, ``text`` its next work.

        Its old session is gone or on its way out. Without a free place it is
        queued, which a stop can still end. Returns whether it was started or
        queued. A caller with ``allow_queue=False`` retries when there is a free place.

        ``same_round`` is for the answer to a question its task agent
        asked: more of the round it was at, not a new one (what was
        refused for the round, and what it has left to hand over, stand).
        ``excerpt`` is what was said in the main dialogue just before,
        for one that is taken up as a new round: kept for it when this
        call is the one that starts or queues it, and not when it only
        joins one that is doing so already.
        """
        if self._closed:
            return False
        held = self._held.get(commission_id)
        if held is not None:
            # Its review is being written down, or its old session files are
            # being removed, this moment. Queueing it changes its status as
            # starting it does, so both wait: what is written is about the
            # commission as it was, and is finished before it goes on.
            await held.wait()
            if self._closed:
                return False
        if still_wanted is not None and not still_wanted():
            # Everything was stopped while this waited. A stop does not end
            # a commission that is over; taken up now, it would start its
            # work after the stop.
            return False
        if await self._ledger.awaits_project_pr(commission_id):
            return False
        # Which session it goes on in is read from the ledger when this
        # process has not had the commission in hand before.
        if not await self._know_session(commission_id) or self._closed:
            return False
        # Before the looks below, which nothing awaited may come between.
        await self._read_limit()
        if still_wanted is not None and not still_wanted():
            # Stopped while the ledger was read.
            return False
        if not allow_queue and (
            commission_id in self._queue or commission_id in self._taking_up or commission_id in self._requeueing
        ):
            return False
        if commission_id in self._queue:
            # An earlier sentence took it up again, and it waits for a place
            # by now (this one read the commission before that was
            # written): it goes along with that one. Queued a second
            # time, it would take the place of the first sentence, or be
            # refused and be lost.
            self._notes.setdefault(commission_id, []).append(text)
            return True
        if commission_id in self._taking_up or commission_id in self._requeueing:
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # The one under way was called off (everything was stopped
                # after it began) and gives up once it gets to look. This
                # sentence came after that: it does not go down with the
                # other, said to have been passed on. It waits for the
                # other to be out of the way and takes the commission up
                # by itself.
                await asyncio.wait([called_off])
                return await self._take_up_again(
                    commission_id,
                    text,
                    still_wanted=still_wanted,
                    same_round=same_round,
                    excerpt=excerpt,
                    from_copy=from_copy,
                    allow_queue=allow_queue,
                )
            # An earlier sentence is taking it up again or queueing it right
            # now: this one goes along with that rather than starting or
            # queueing a second time, which would then be refused.
            self._notes.setdefault(commission_id, []).append(text)
            return True
        if commission_id not in self._sessions and self._take_place(commission_id):
            # As in ``submit``: a task of its own that shutting down waits for,
            # so a caller cancelled meanwhile does not leave a half set-up
            # session behind a commission that says it is working.
            self._taking_up.add(commission_id)
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            if from_copy:
                self._notes.setdefault(commission_id, [])[0:0] = from_copy
            launch = self._spawn(self._launch(commission_id, prompt=text, still_wanted=still_wanted))
            self._note_under_way(commission_id, still_wanted, launch)

            def taken_up(_done: Any) -> None:
                self._taking_up.discard(commission_id)
                # A start that failed left the commission over while it was
                # still on its way here: its session is let go now.
                self._settle_hold_of(commission_id)

            launch.add_done_callback(taken_up)
            return await asyncio.shield(launch)
        if not allow_queue:
            return False
        # Its old session is still on its way out, or no place is free: it is
        # queued. That runs as a task shutting down waits for, so a shutdown
        # while the status is written still finds the commission afterwards.
        # Marked at once, before anything is awaited, so a sentence arriving
        # meanwhile joins this one (and a closing old session's ``_release``
        # keeps ``from_copy`` in ``_notes`` instead of discarding it).
        release_requeue = ActiveSetFence(self._requeueing).claim(commission_id)
        try:
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            if from_copy:
                self._notes.setdefault(commission_id, [])[0:0] = from_copy
            queueing = self._spawn(
                self._requeue(
                    commission_id,
                    text,
                    still_wanted=still_wanted,
                    release_requeue=release_requeue,
                )
            )
        except BaseException:
            release_requeue()
            raise
        queueing.add_done_callback(release_requeue)
        self._note_under_way(commission_id, still_wanted, queueing)
        return await asyncio.shield(queueing)

    def _new_round_of(
        self, commission_id: str, *, same_round: bool = False, excerpt: list[Any] | None = None
    ) -> None:
        """Note that a commission is taken up again: started now, or queued for a place.

        Its session has something new to be worked on in it (it may be
        summed up again once that is over, ``_new_work_in``). And
        whether more may be used was refused for the round that is over:
        that may still be on record, since this can come before the hold
        on its session is looked at, which is where it is forgotten.
        Kept, the new round would be told to hand over at once instead
        of the user being asked.

        Not so for more of the same round (``same_round``: the answer to
        a question the task agent asked, in a session that was closed
        meanwhile): the user answers that question, and is not asked
        about usage a second time; what the task agent had left to hand
        over stands as well.

        ``excerpt`` takes the place of what was kept for the commission
        before: this is where a round becomes this call's.
        """
        self._new_work_in(self._session_of.get(commission_id), self._idle_stops)
        if not same_round:
            self._refused_more.discard(commission_id)
            self._winding_up.pop(commission_id, None)
            self._excerpts.pop(commission_id, None)
            if excerpt:
                self._excerpts[commission_id] = excerpt

    def _note_under_way(
        self, commission_id: str, still_wanted: Callable[[], bool] | None, task: asyncio.Future[Any]
    ) -> None:
        """Keep, for as long as it runs, the task that takes a commission up again for a sentence that may be called off."""
        if still_wanted is None:
            return
        entry = (still_wanted, task)
        self._under_way[commission_id] = entry

        def over(_done: Any) -> None:
            if self._under_way.get(commission_id) is entry:
                del self._under_way[commission_id]

        # Before whoever waits for the task goes on: callbacks run in the
        # order they were added.
        task.add_done_callback(over)

    def _called_off(self, commission_id: str) -> asyncio.Future[Any] | None:
        """Return the task that is taking a commission up again when what it does that for is no longer wanted.

        Everything was stopped after it began, say: it gives the commission
        up, or ends it, once it gets to look. What is said of the
        commission until then was said after the stop, and is not the
        stop's to end.
        """
        under_way = self._under_way.get(commission_id)
        if under_way is None or under_way[0]():
            return None
        return under_way[1]

    async def _requeue(
        self,
        commission_id: str,
        text: str,
        *,
        still_wanted: Callable[[], bool] | None = None,
        release_requeue: Callable[[], None] | None = None,
    ) -> bool:
        # Marked (by the caller) while the status is written: the old
        # session's end meanwhile then keeps the candidate plugins and notes
        # for the retry.
        self._requeueing.add(commission_id)
        try:
            moved = await self._ledger.transition(commission_id, "queued", reason="taken up again; waiting for a place")
        finally:
            if release_requeue is not None:
                release_requeue()
            else:
                self._requeueing.discard(commission_id)
        stopped = False
        if moved.applied and self._closed:
            # Shutting down emptied the queue while the status was written.
            await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
        elif moved.applied and still_wanted is not None and not still_wanted():
            # Everything was stopped while the status was written: the stop
            # looked at a commission that was over, and from here on it
            # waits for a place with nothing to end it. It is stopped here,
            # as it would have been there. (Queued, a later stop finds it:
            # nothing more is asked when it gets its place.)
            await self._ledger.transition(commission_id, "cancelled", reason=_STOPPED_MEANWHILE_REASON)
            stopped = True
            # Over for good, as after any stop: nothing said is kept for it.
            self._carried.pop(commission_id, None)
            self._notes.pop(commission_id, None)
        if not moved.applied or self._closed or stopped:
            if commission_id not in self._sessions:
                self._candidates.pop(commission_id, None)
                self._notes.pop(commission_id, None)
                # Not queued after all (it was stopped meanwhile, say).
                self._settle_hold_of(commission_id)
            return False
        self._resume[commission_id] = text
        if still_wanted is not None and commission_id in self._pr_repair_starts:
            self._queued_wanted[commission_id] = still_wanted
        if commission_id not in self._queue:
            self._queue.append(commission_id)
        # A place may have come free while the status was written; the queue
        # was empty then, so nothing took it. Move it on now.
        if len(self._sessions) < self.limit:
            self._spawn(self._start_next())
        return True

    async def answer(
        self,
        commission_id: str,
        text: str,
        choice: str | None = None,
        *,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        replied_in_chat: bool = False,
        has_note: bool = False,
        user_text: str | None = None,
        split_reason: str = "",
        also_new: str = "",
    ) -> bool:
        """Give the user's answer to a commission that waits for it.

        ``selected`` is which options of the questions put with
        ``ask_user_question`` the user picked with a button
        (``build_answers``); nothing else that is asked reads it.

        ``question_id`` is which question the answer was read against
        (the ``id`` of what the commission asked, as the ledger had
        it then). Reading a sentence as an answer takes a while, and
        that question may be answered or gone by now, with another
        one waiting in its place: the answer is not that one's, and
        is turned away with nothing changed. Not said (None), the
        answer is for whichever question waits.
        """
        session = self._sessions.get(commission_id) or self._direct_questions.get(commission_id)
        if session is None:
            return await self._answer_closed(
                commission_id,
                text,
                question_id=question_id,
                selected=selected,
                replied_in_chat=replied_in_chat,
            )
        if session.unloaded_for_wait:
            # Unload handoff in flight: accept one matching answer and hand it
            # to cold resume once ``closed`` releases the slot.
            if commission_id in self._answering_closed:
                return False
            if question_id is not None and question_id != session.unloaded_question_id:
                return False
            if session.unloaded_answer is not None:
                return False
            session.unloaded_answer = (text, question_id, selected, replied_in_chat)
            return True
        if question_id is not None and question_id != session.question_id:
            return False
        if session.question is not None and not session.question.done():
            if session.at_answer is not None:
                # With nothing awaited between this and the answer being
                # in: whoever asked gets to go on only later.
                session.at_answer()
            answer_payload: dict[str, Any] = {
                "text": text,
                "choice": choice,
                "selected": selected,
                "replied_in_chat": replied_in_chat,
                "has_note": bool(has_note),
            }
            if user_text is not None:
                answer_payload["user_text"] = user_text
            if split_reason:
                answer_payload["split_reason"] = split_reason
            if also_new:
                answer_payload["also_new"] = also_new
            session.question.set_result(answer_payload)
            return True
        if session.awaiting_prompt and self._runtime_of(session) is not None:
            if not session.run_ended:
                # The run that asked is still winding down. The answer is kept
                # and handed over the moment it has ended. A question takes
                # one answer: a later one does not replace the kept one.
                if session.held_answer is not None or session.untaken_answer is not None:
                    return False
                session.held_answer = text
                return True
            return await self._deliver_answer(session, text)
        return False

    async def _answer_closed(
        self,
        commission_id: str,
        text: str,
        *,
        claimed: bool = False,
        release_claim: Callable[[], None] | None = None,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        replied_in_chat: bool = False,
    ) -> bool:
        """Answer a ``waiting`` report or unloaded ``questions`` prompt whose session closed meanwhile.

        A runtime with nothing to do exits after a while and closes its idle
        sessions, those waiting for an answer included (MULTI-09). The answer
        then takes the commission up again where its transcript ends. ``claimed``
        is True for an answer its session kept, claimed for it when the session
        closed.
        """
        if not claimed:
            if self._closed or commission_id in self._answering_closed:
                # Another answer is taking it up again: that one is its next work.
                return False
            release_claim = self._claim_answering_closed(commission_id)
        try:
            if self._closed:
                return False
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.route != "task_agent" or commission.status != "waiting_user":
                return False
            question = commission.question() or {}
            qkind = question.get("kind")
            if qkind not in ("report", "questions"):
                return False
            if question_id is not None and question_id != question.get("id"):
                # Read against another question than the one it waits with now.
                return False
            resumed_text = text
            if qkind == "questions":
                from nekopower.runtime.tools.host_tools import render_answers

                qs = list(question.get("questions") or [])
                built = build_answers(qs, text, selected)
                if replied_in_chat:
                    built["replied_in_chat"] = True
                resumed_text = render_answers(built)
            await self._ledger.append_event(commission_id, "answered", {"text": resumed_text, "resumed": True})
            return await self._take_up_again(commission_id, resumed_text, same_round=True)
        finally:
            if release_claim is not None:
                release_claim()
            elif not self._answering_closed_refs.get(commission_id):
                self._answering_closed.discard(commission_id)

    async def redirect(
        self,
        commission_id: str,
        text: str,
        *,
        spare_background_jobs: bool = True,
    ) -> bool:
        """Soft-interrupt a working task agent and redirect it in the same hot session (LOOP-16)."""
        if self._closed or not text.strip():
            return False
        session = self._sessions.get(commission_id)
        if session is None or session.closing or session.runtime_name != RUNTIME_BUILTIN:
            return False
        runtime = self._runtime_of(session)
        if runtime is None:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.status != "working":
            return False
        if self._closed or self._sessions.get(commission_id) is not session or session.closing:
            return False
        try:
            await self._ledger.append_event(
                commission_id,
                "redirected",
                {"text": text, "spare_background_jobs": spare_background_jobs},
            )
        except Exception:  # noqa: BLE001 - best-effort redirect audit failure aborts redirect
            logger.warning("recording soft redirect for commission %s failed", commission_id, exc_info=True)
            return False
        if self._closed or self._sessions.get(commission_id) is not session or session.closing:
            return False
        session.sent += 1
        number = session.sent
        session.serial += 1
        serial = session.serial
        session.numbered[serial] = number
        session.idle = False
        try:
            await runtime.redirect(
                session.session_id,
                text,
                human=True,
                serial=serial,
                spare_background_jobs=spare_background_jobs,
            )
            return True
        except asyncio.CancelledError:
            _withdraw(session, serial)
            raise
        except Exception:  # noqa: BLE001 - withdraw unsent input so earlier run ends are not stalled
            _withdraw(session, serial)
            logger.warning("soft redirect for commission %s failed", commission_id, exc_info=True)
            return False

    async def ask_ephemeral(
        self,
        commission_id: str,
        question: str,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Run a zero-tool, non-persisted one-shot side-question on an active session (LOOP-19/20)."""
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if not question.strip():
            raise ValueError("question must be a non-empty string")
        session = self._sessions.get(commission_id)
        if session is None or session.closing:
            raise LookupError("commission has no active session")
        if session.runtime_name != RUNTIME_BUILTIN:
            raise RuntimeError("ephemeral side-questions are only supported in the built-in runtime")
        runtime = self._runtime_of(session)
        if runtime is None:
            raise LookupError("commission runtime is unavailable")
        if session.wind_up_left is not None or session.wound_up:
            raise RuntimeError("commission token budget exhausted")
        limit = await self._usage_limit()
        if limit > 0:
            async with self._usage_read():
                standing = await self._ledger.usage_standing(commission_id)
                owed = await self._owed_tokens(standing.root) if standing is not None else 0
            if standing is not None:
                cap = standing.allowed if standing.allowed is not None else limit
                if standing.used + owed >= cap:
                    raise RuntimeError("commission token budget exhausted")
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if self._sessions.get(commission_id) is not session or session.closing:
            raise LookupError("commission has no active session")
        prepaid_ephemeral = False
        if session.free and self._meter is not None:
            if (
                getattr(self, "_token_meter", None) is not None
                or getattr(self, "_quota_check", None) is not None
                or bool(getattr(self, "_quota_out", False))
            ):
                await self._caught_up()
                if self._closed:
                    from nekopower.host.service import HostShuttingDown

                    raise HostShuttingDown("the host is shutting down")
                if self._sessions.get(commission_id) is not session or session.closing:
                    raise LookupError("commission has no active session")
            if self._quota_out:
                now = self._ledger._clock()
                asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
                if now < asked_again_at:
                    raise RuntimeError("daily free quota exhausted")
                if getattr(self, "_quota_check", None) is not None:
                    if await self._check_shared_free_quota_blocked(commission_id):
                        raise RuntimeError("daily free quota exhausted")
                    if self._closed:
                        from nekopower.host.service import HostShuttingDown

                        raise HostShuttingDown("the host is shutting down")
                    if self._sessions.get(commission_id) is not session or session.closing:
                        raise LookupError("commission has no active session")
            req_checked_at = self._ledger._clock()
            deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
            metered_ok = False
            try:
                allowed = bool(await self._meter(commission_id))
                metered_ok = True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a meter that cannot count does not block
                logger.warning("counting an ephemeral side-question request failed", exc_info=True)
                allowed = True
            if metered_ok:
                if allowed:
                    if int(getattr(self, "_quota_deny_epoch", 0)) == deny_epoch:
                        self._note_quota(True)
                    prepaid_ephemeral = True
                else:
                    self._note_quota(False, asked_again=bool(self._quota_out), now=req_checked_at)
                    raise RuntimeError("daily free quota exhausted")
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if self._sessions.get(commission_id) is not session or session.closing:
            raise LookupError("commission has no active session")
        ask_id = uuid.uuid4().hex
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._ephemeral_waiters[ask_id] = fut
        if prepaid_ephemeral:
            self._prepaid_ephemeral_asks.add(ask_id)
        try:
            await runtime.ask_ephemeral(session.session_id, ask_id, question)
            event = await asyncio.wait_for(fut, timeout=max(0.5, float(timeout)))
            answer_text = str(event.get("answer") or event.get("text") or "")
            return {
                "ask_id": ask_id,
                "answer": answer_text,
                "text": answer_text,
                "needs_disk": bool(event.get("needs_disk")),
                "cancelled": bool(event.get("cancelled")),
                "error": event.get("error"),
            }
        except asyncio.TimeoutError:
            self._ephemeral_waiters.pop(ask_id, None)
            try:
                await runtime.cancel_ephemeral(session.session_id, ask_id)
            except Exception:  # noqa: BLE001 - best-effort cancel
                pass
            return {
                "ask_id": ask_id,
                "answer": "",
                "text": "",
                "needs_disk": False,
                "cancelled": True,
                "error": "ephemeral side-question timed out",
            }
        except asyncio.CancelledError:
            self._ephemeral_waiters.pop(ask_id, None)
            try:
                await runtime.cancel_ephemeral(session.session_id, ask_id)
            except Exception:  # noqa: BLE001 - best-effort cancel
                pass
            raise
        finally:
            self._prepaid_ephemeral_asks.discard(ask_id)
            self._ephemeral_waiters.pop(ask_id, None)

    async def side_ask(
        self,
        session_id: str,
        question: str,
        *,
        allow_tools: bool = False,
        timeout: float = 45.0,
        max_turns: int = 4,
        model_override: Any = None,
    ) -> dict[str, Any]:
        """Answer a read-only side question against any session without mutating parent state.

        When the session is actively running in the built-in runtime and
        ``allow_tools`` is False, delegates to the fast zero-tool ``ask_ephemeral``
        path (reusing the live prompt cache). When the session is idle/asleep/
        archived or ``allow_tools`` is True, forks the parent's transcript into a
        temporary directory, opens an isolated strictly read-only session framed
        with ``SIDE_CONVERSATION_BOUNDARY``, runs up to ``max_turns``, and removes
        all temporary files on exit.
        """
        import shutil
        from pathlib import Path

        from config.prompts import prompts_nekopower as texts
        from nekopower.runtime.fork import ForkError, fork_record
        from nekopower.runtime.host import HostCallbacks
        from nekopower.runtime.protocol import RuntimeLimits, TaskAgentSpec
        from nekopower.runtime.session import TaskAgentSession
        from nekopower.runtime.tools import STREAM_PRE_DISPATCH_TOOLS, tool_schemas
        from .types import _in_builtin, _in_dsh

        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        cleaned = str(question or "").strip()
        if not cleaned:
            raise ValueError("question must be a non-empty string")

        # Fast path: live built-in session with zero-tool side-question.
        if not allow_tools and model_override is None:
            holder = self._held_by.get(session_id)
            live = self._sessions.get(holder) if holder is not None else None
            if (
                holder is not None
                and live is not None
                and not live.closing
                and live.runtime_name == RUNTIME_BUILTIN
            ):
                ephemeral = await self.ask_ephemeral(holder, cleaned, timeout=timeout)
                return {
                    **ephemeral,
                    "session_id": session_id,
                    "mode": "ephemeral",
                    "read_only": True,
                    "allow_tools": False,
                }

        kept = await self._ledger.get_session(session_id)
        if kept is None:
            raise LookupError(f"session not found: {session_id}")
        source_dir = self._session_dir_of(kept)
        has_record = await asyncio.to_thread(_in_builtin, source_dir)
        if not has_record:
            if await asyncio.to_thread(_in_dsh, source_dir):
                raise RuntimeError("read-only side-ask fork is only supported in the built-in runtime")
            raise LookupError(f"session has no readable transcript: {session_id}")

        choice = await self.session_model(kept, record=False)
        if choice.config is None:
            if model_override is None:
                raise RuntimeError("no model configured for side-ask")
            model_cfg = await self._model_of({"model": "side-ask-override"}, resolve_fallback=False)
        else:
            cfg = {
                **choice.config,
                "max_output_tokens": min(int(choice.config.get("max_output_tokens") or 2_048), 2_048),
                "request_timeout_seconds": max(5.0, float(timeout)),
                "max_retries": 0,
            }
            model_cfg = await self._model_of(cfg, resolve_fallback=False)

        # Resolve any active / under-way commission tied to this session so token
        # budget checks and UsageEvent ledger accounting share the same budget and
        # quota enforcement as ``ask_ephemeral`` and normal commission turns.
        commission_id = self._held_by.get(session_id)
        if commission_id is None:
            hand = await self._ledger.usage_in_hand(session_id)
            if hand is not None and hand[1] is not None:
                commission_id = hand[1].id
        uses_free = bool(getattr(choice, "free", False))
        usage_key = commission_id or f"side_ask:{session_id}"
        usage_tasks: list[asyncio.Task[Any]] = []
        budget_stop_reason: str | None = None
        prepaid_requests = 0

        async def _flush_usage_tasks() -> None:
            while usage_tasks:
                batch = list(usage_tasks)
                usage_tasks.clear()
                results = await asyncio.gather(*batch, return_exceptions=True)
                for res in results:
                    if isinstance(res, BaseException) and not isinstance(res, asyncio.CancelledError):
                        logger.warning("recording side-ask usage failed: %s", res)
            await self._caught_up()

        async def _check_and_charge_request(*, charge: bool = True) -> str | None:
            if self._closed:
                from nekopower.host.service import HostShuttingDown

                raise HostShuttingDown("the host is shutting down")
            await _flush_usage_tasks()
            if self._closed:
                from nekopower.host.service import HostShuttingDown

                raise HostShuttingDown("the host is shutting down")
            if commission_id is not None:
                active_sess = self._sessions.get(commission_id)
                if active_sess is not None and (active_sess.wind_up_left is not None or active_sess.wound_up):
                    return "commission token budget exhausted"
                limit = await self._usage_limit()
                if limit > 0:
                    async with self._usage_read():
                        standing = await self._ledger.usage_standing(commission_id)
                        owed = await self._owed_tokens(standing.root) if standing is not None else 0
                    if standing is not None:
                        cap = standing.allowed if standing.allowed is not None else limit
                        if standing.used + owed >= cap:
                            return "commission token budget exhausted"
            if uses_free:
                if self._quota_out:
                    now = self._ledger._clock()
                    asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
                    if now < asked_again_at:
                        return "daily free quota exhausted"
                if getattr(self, "_quota_check", None) is not None:
                    if await self._check_shared_free_quota_blocked(usage_key):
                        return "daily free quota exhausted"
                if charge and self._meter is not None:
                    req_checked_at = self._ledger._clock()
                    deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
                    metered_ok = False
                    try:
                        allowed = bool(await self._meter(usage_key))
                        metered_ok = True
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - a meter that cannot count does not block
                        logger.warning("counting a side-ask request failed", exc_info=True)
                        allowed = True
                    if metered_ok:
                        if allowed:
                            if int(getattr(self, "_quota_deny_epoch", 0)) == deny_epoch:
                                self._note_quota(True)
                        else:
                            self._note_quota(False, asked_again=bool(self._quota_out), now=req_checked_at)
                            return "daily free quota exhausted"
            return None

        # Pre-flight read-only budget/quota check before allocating tempdir or copying records.
        # Actual free-request metering happens only after the forked session opens cleanly.
        denied_reason = await _check_and_charge_request(charge=False)
        if denied_reason is not None:
            raise RuntimeError(denied_reason)

        async def _side_ask_budget(_fork_sid: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal prepaid_requests, budget_stop_reason
            del _fork_sid, payload
            if self._closed:
                return {"stop": True}
            if prepaid_requests > 0:
                prepaid_requests -= 1
                return {}
            reason = await _check_and_charge_request()
            if reason is not None:
                budget_stop_reason = reason
                return {"stop": True}
            return {}

        async def _account_usage(usage_ev: dict[str, Any]) -> None:
            await self._note_usage(session_id, commission_id, usage_ev)
            if uses_free:
                clock = getattr(self._ledger, "_clock", None)
                checked_at: float | None = clock() if callable(clock) else None
                if not await self._record_free_tokens(True, usage_key, usage_ev):
                    if checked_at is not None:
                        self._note_quota(False, now=checked_at)
                    else:
                        self._note_quota(False)

        ask_id = uuid.uuid4().hex
        side_ask_root = await asyncio.to_thread(self._paths.side_ask_temp_dir)
        temp_dir = side_ask_root / f"neko-sideask-{ask_id}"
        norm_temp_dir = os.path.normcase(os.path.normpath(str(temp_dir)))
        # Register before creating on disk so concurrent orphan reconciliation never
        # mistakes this live side-ask directory for a crash leftover.
        self._side_ask_dirs.add(norm_temp_dir)
        session_obj: TaskAgentSession | None = None
        make_dir_task: asyncio.Future[Any] | None = None
        fork_task: asyncio.Future[Any] | None = None
        try:
            def _make_side_ask_dir() -> None:
                side_ask_root.mkdir(parents=True, exist_ok=True)
                temp_dir.mkdir(parents=True, exist_ok=False)

            make_dir_task = asyncio.ensure_future(asyncio.to_thread(_make_side_ask_dir))
            make_dir_task.add_done_callback(lambda done: done.cancelled() or done.exception())
            await asyncio.shield(make_dir_task)
            fork_task = asyncio.ensure_future(asyncio.to_thread(fork_record, source_dir, temp_dir))
            fork_task.add_done_callback(lambda done: done.cancelled() or done.exception())
            try:
                await asyncio.shield(fork_task)
            except ForkError as exc:
                raise LookupError(str(exc)) from exc

            all_known = set(tool_schemas()) | {
                "more_tools",
                "subagent",
                "report",
                "ask_user",
                "note_lesson",
                "read_session",
                "message_session",
                "schedule",
            }
            if allow_tools:
                disabled = sorted(all_known - set(STREAM_PRE_DISPATCH_TOOLS))
                turn_limit = min(max(1, int(max_turns)), 6)
                head_tag = "side_ask_readonly"
            else:
                disabled = sorted(all_known)
                turn_limit = 1
                head_tag = "side_ask_notools"

            resolved_workdir = Path(self._workdir_of(kept, source_dir))
            if not kept.workdir and not resolved_workdir.is_dir():
                resolved_workdir = source_dir

            space_root: str | None = None
            if self._space is not None:
                try:
                    space_root = str(self._paths.space().root)
                except Exception:  # noqa: BLE001 - optional hint must not block side-ask
                    space_root = None

            spec = TaskAgentSpec(
                session_id=f"sideask-{ask_id[:12]}",
                workdir=str(resolved_workdir),
                session_dir=str(temp_dir),
                model=model_cfg,
                head_of=head_tag,
                top_level=False,
                limits=RuntimeLimits(max_turns=turn_limit),
                disabled_tools=disabled,
                space_root=space_root,
            )

            chunks: list[str] = []
            loop = asyncio.get_running_loop()
            done: asyncio.Future[dict[str, Any]] = loop.create_future()

            def _ev_get(event: Any, field: str, default: Any = None) -> Any:
                return event.get(field, default) if isinstance(event, dict) else getattr(event, field, default)

            override_model = ""
            if model_override is not None:
                for attr in ("model", "model_name"):
                    cand = getattr(model_override, attr, None)
                    if isinstance(cand, str) and cand.strip():
                        override_model = cand.strip()
                        break
                if not override_model:
                    cand_cfg = getattr(model_override, "config", None)
                    cand_name = getattr(cand_cfg, "model", None) if cand_cfg is not None else None
                    if isinstance(cand_name, str) and cand_name.strip():
                        override_model = cand_name.strip()
            side_ask_primary_model = override_model or str(getattr(model_cfg, "model", "") or "task_agent")
            fb_cfg = getattr(model_cfg, "fallback_model", None)
            side_ask_fallback_model = str(getattr(fb_cfg, "model", "") or "")

            def _emit(event: Any) -> None:
                kind = _ev_get(event, "type")
                if kind == "text":
                    delta = _ev_get(event, "delta", "")
                    if delta:
                        chunks.append(str(delta))
                elif kind == "usage":
                    # Omit context_tokens (0) so the ephemeral fork never overwrites
                    # the parent session's recorded context length while still billing
                    # all tokens/requests to the ledger and free quota.
                    is_summary = bool(_ev_get(event, "summary", False))
                    is_fallback = bool(_ev_get(event, "fallback", False))
                    usage_ev = {
                        "type": "usage",
                        "input": _ev_get(event, "input", 0) or 0,
                        "output": _ev_get(event, "output", 0) or 0,
                        "cache_read": _ev_get(event, "cache_read", 0) or 0,
                        "cache_write": _ev_get(event, "cache_write", 0) or 0,
                        "context_tokens": 0,
                        "summary": is_summary,
                        "fallback": is_fallback,
                    }
                    tracker_model = (
                        side_ask_fallback_model if is_fallback and side_ask_fallback_model else side_ask_primary_model
                    )
                    tracker_call_type = "task_agent_compact" if is_summary else "task_agent_side_ask"
                    self._record_token_tracker_usage(
                        usage_ev,
                        model=tracker_model,
                        call_type=tracker_call_type,
                    )
                    usage_tasks.append(loop.create_task(_account_usage(usage_ev)))
                elif kind == "model_fallback":
                    from_model = str(_ev_get(event, "from_model", "") or "") or side_ask_primary_model
                    fb_call_type = "task_agent_compact" if bool(_ev_get(event, "summary", False)) else "task_agent_side_ask"
                    self._record_token_tracker_error(model=from_model, call_type=fb_call_type)
                elif kind == "model_error":
                    err_model = str(_ev_get(event, "model", "") or "") or side_ask_primary_model
                    err_call_type = "task_agent_compact" if bool(_ev_get(event, "summary", False)) else "task_agent_side_ask"
                    self._record_token_tracker_error(model=err_model, call_type=err_call_type)
                elif kind == "ended":
                    if bool(_ev_get(event, "model_error", False)):
                        failed_model = str(_ev_get(event, "error_model", "") or "") or side_ask_primary_model
                        self._record_token_tracker_error(model=failed_model, call_type="task_agent_side_ask")
                    if not done.done():
                        done.set_result(
                            {
                                "reason": _ev_get(event, "reason", "completed"),
                                "text": _ev_get(event, "text", ""),
                                "error": _ev_get(event, "error"),
                            }
                        )

            session_obj = await TaskAgentSession.open(
                spec,
                HostCallbacks(budget=_side_ask_budget),
                _emit,
                model=model_override,
            )
            # Charge the first turn only once the temp fork & session are ready to prompt.
            denied_reason = await _check_and_charge_request(charge=True)
            if denied_reason is not None:
                raise RuntimeError(denied_reason)
            prepaid_requests = 1
            framed = (
                f"{texts.SIDE_CONVERSATION_BOUNDARY}\n\n"
                f"User side question:\n{cleaned}"
            )
            session_obj.prompt(framed, human=True)
            try:
                outcome = await asyncio.wait_for(done, timeout=max(0.5, float(timeout)))
            except asyncio.TimeoutError:
                session_obj.abort()
                return {
                    "ask_id": ask_id,
                    "session_id": session_id,
                    "answer": "",
                    "text": "",
                    "mode": "readonly_fork",
                    "read_only": True,
                    "allow_tools": bool(allow_tools),
                    "cancelled": True,
                    "error": "side-ask timed out",
                }

            answer_text = (str(outcome.get("text") or "") or "".join(chunks)).strip()
            reason = str(outcome.get("reason") or "completed")
            error_msg = outcome.get("error") or budget_stop_reason
            return {
                "ask_id": ask_id,
                "session_id": session_id,
                "answer": answer_text,
                "text": answer_text,
                "mode": "readonly_fork",
                "read_only": True,
                "allow_tools": bool(allow_tools),
                "cancelled": reason == "aborted",
                "error": error_msg,
            }
        finally:
            try:
                if session_obj is not None:
                    try:
                        await session_obj.close()
                    except Exception:  # noqa: BLE001 - best-effort cleanup of temp side-ask session
                        pass
                try:
                    await _flush_usage_tasks()
                except Exception:  # noqa: BLE001 - best-effort flush of fork usage accounting
                    logger.warning("flushing side-ask usage tasks failed", exc_info=True)
            finally:
                async def _cleanup_side_ask_dir() -> None:
                    try:
                        # Wait for any in-flight dir creation or fork copy worker thread to
                        # settle before deleting ``temp_dir`` so cancellation mid-setup cannot
                        # race ``rmtree`` ahead of directory creation or open file handles.
                        for pending_io in (make_dir_task, fork_task):
                            if pending_io is not None and not pending_io.done():
                                try:
                                    await pending_io
                                except Exception:  # noqa: BLE001 - best-effort wait before rmtree
                                    pass
                                except asyncio.CancelledError:
                                    if not pending_io.cancelled():
                                        raise
                        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
                    finally:
                        self._side_ask_dirs.discard(norm_temp_dir)

                rm_task = asyncio.ensure_future(_cleanup_side_ask_dir())
                rm_task.add_done_callback(lambda done: done.cancelled() or done.exception())
                await asyncio.shield(rm_task)

    async def context_breakdown(self, session_id: str) -> dict[str, Any] | None:
        """Return a 6-part token diagnostic breakdown for ``session_id`` (LOOP-26)."""
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW
        from nekopower.runtime.context import (
            ContextPolicy,
            compact_ratio,
            estimate_tokens,
            output_allowance,
        )
        from nekopower.runtime.loop.session import JsonlSessionStorage, SessionState
        from nekopower.runtime.protocol import ModelConfig
        from nekopower.runtime.snapshot import read_snapshot
        from utils.tokenize import count_tokens

        # Fast path: live InProcessRuntime session has exact live measurements.
        builtin = self._runtimes.get(RUNTIME_BUILTIN)
        if builtin is not None:
            core = getattr(builtin, "_core", None)
            live_sess = getattr(core, "_sessions", {}).get(session_id) if core is not None else None
            if live_sess is not None and hasattr(live_sess, "context_breakdown"):
                return await live_sess.context_breakdown()

        record = await self._ledger.get_session(session_id)
        if record is None:
            return None
        resolved_window = int(TASK_AGENT_CONTEXT_WINDOW)
        resolved_compact_at: int | None = None
        resolved_max_output = int(ModelConfig.model_fields["max_output_tokens"].default)
        estimated = True
        try:
            choice = await self.session_model(record, record=False)
            cfg = choice.config if choice is not None else None
            if isinstance(cfg, dict) and cfg.get("model"):
                resolved_window = int(cfg.get("context_window") or await self._context_window(cfg))
                raw_compact_at = cfg.get("compact_at")
                if isinstance(raw_compact_at, int) and not isinstance(raw_compact_at, bool) and raw_compact_at > 0:
                    resolved_compact_at = raw_compact_at
                else:
                    resolved_compact_at = await self._compact_at(cfg)
                if cfg.get("max_output_tokens"):
                    resolved_max_output = int(cfg["max_output_tokens"])
        except Exception:  # noqa: BLE001 - fall back to configured default window
            logger.debug("resolving context window for diagnostic breakdown failed", exc_info=True)
        session_dir = await asyncio.to_thread(self._session_dir_of, record)

        def _compute() -> dict[str, Any]:
            snapshot = read_snapshot(session_dir)
            system_tokens = count_tokens(snapshot.system) if snapshot is not None else 0
            tools_tokens = (
                count_tokens(
                    json.dumps(
                        [[t.name, t.description, dict(t.parameters)] for t in snapshot.tools],
                        ensure_ascii=False,
                    )
                )
                if snapshot is not None
                else 0
            )
            from nekopower.runtime.loop.session.jsonl import entries_from_json_lines
            from nekopower.runtime.transcript_io import read_transcript_bytes, resolve_transcript_path

            transcript_path = resolve_transcript_path(session_dir)
            messages_tokens = 0
            parse_fallback = False
            if transcript_path is not None and transcript_path.is_file():
                try:
                    raw_bytes = read_transcript_bytes(transcript_path)
                    lines = raw_bytes.decode("utf-8").splitlines()
                    entries = entries_from_json_lines(lines)
                    state = SessionState.from_entries(entries) if entries else None
                    if state is not None:
                        messages_tokens = sum(estimate_tokens(msg) for msg in state.messages)
                except Exception:  # noqa: BLE001 - best-effort diagnostic without double-counting prefix
                    parse_fallback = True
                    recorded_total = max(0, int(getattr(record, "context_tokens", 0) or 0))
                    messages_tokens = max(0, recorded_total - (system_tokens + tools_tokens))
            window = max(4_000, resolved_window)
            policy = ContextPolicy(
                window=window,
                max_output=output_allowance(window, resolved_max_output),
                threshold_ratio=compact_ratio(window, resolved_compact_at),
            )
            used = system_tokens + tools_tokens + messages_tokens
            free_before_compact = max(0, policy.threshold - used)
            free_hard = max(0, policy.window - used)
            compact_buffer = min(max(0, policy.window - policy.threshold), free_hard)
            return {
                "system": system_tokens,
                "tools": tools_tokens,
                "space_brief": 0,
                "messages": messages_tokens,
                "compact_buffer": compact_buffer,
                "free": free_before_compact,
                "free_hard": free_hard,
                "total_used": used,
                "compaction_window": policy.threshold,
                "hard_limit": policy.window,
                "estimated": estimated or parse_fallback,
            }

        return await asyncio.to_thread(_compute)

    async def _deliver_answer(self, session: _Session, text: str) -> bool:
        """Give an idle session the answer to its ``waiting`` report as its next work."""
        commission_id = session.commission_id
        if session.untaken_answer is not None:
            # Another answer is on its way to it: that one is its next work.
            return False
        # Marked before anything is awaited: a session that closes meanwhile
        # leaves the answer to its end, which takes the commission up again.
        session.untaken_answer = text
        moved = await self._ledger.transition(commission_id, "working", reason="the user answered")
        if not moved.applied:
            if session.untaken_answer == text:
                session.untaken_answer = None
            return False
        session.awaiting_prompt = False
        session.held_answer = None
        await self._ledger.append_event(commission_id, "answered", {"text": text})
        if self._sessions.get(commission_id) is not session or session.untaken_answer != text:
            # Closed while the status was written: its end has the answer.
            return True
        runtime = self._runtime_of(session)
        try:
            await self._send_text(runtime, session, "prompt", text)
        except BaseException:
            session.untaken_answer = None
            raise
        if not await self._drain_steered_notes(commission_id, session):
            self._spawn(self._retry_steered_notes(commission_id, session))
        return True

    async def _drain_steered_notes(self, commission_id: str, session: _Session) -> bool:
        """Steer queued notes onto ``session`` without re-queuing earlier delivered notes.

        Returns True when all queued notes were delivered or handed off to
        ``_wake_working``. On transient transport error, preserves the failed
        note and unattempted suffix in ``self._notes`` with ``session.keep_notes = True``
        and returns False so the caller can retry or hand off on session close.
        """
        runtime = self._runtime_of(session)
        if runtime is None:
            return not self._notes.get(commission_id)
        notes = self._notes.pop(commission_id, [])
        for idx, note in enumerate(notes):
            note_human = not isinstance(note, (_Handed, _Unsaid, _Found, _NonHumanNote, self._TaintedNote))
            try:
                sent = await self._send_text(runtime, session, "steer", note, human=note_human)
            except asyncio.CancelledError:
                self._notes[commission_id] = [*notes[idx:], *self._notes.get(commission_id, [])]
                session.keep_notes = True
                raise
            except Exception:  # noqa: BLE001 - preserve unsent suffix and keep_notes for retry/handoff
                self._notes[commission_id] = [*notes[idx:], *self._notes.get(commission_id, [])]
                session.keep_notes = True
                logger.warning("steering queued note for commission %s failed; preserving suffix", commission_id, exc_info=True)
                return False
            if not sent:
                if notes[idx + 1 :]:
                    self._notes[commission_id] = [*notes[idx + 1 :], *self._notes.get(commission_id, [])]
                    session.keep_notes = True
                elif not session.unloaded_for_wait:
                    session.keep_notes = False
                await self._wake_working(
                    commission_id,
                    note,
                    reason="its idle session was closed; a queued note takes it up again",
                    human=note_human,
                )
                return True
        if not self._notes.get(commission_id) and not session.unloaded_for_wait:
            session.keep_notes = False
        return True

    async def _handoff_preserved_notes(self, commission_id: str) -> None:
        """Hand off notes preserved across a session close/failure without silent drop."""
        if self._closed:
            return
        notes = self._notes.get(commission_id)
        if not notes:
            return
        first = notes.pop(0)
        if not notes:
            self._notes.pop(commission_id, None)
        note_human = not isinstance(first, (_Handed, _Unsaid, _Found, _NonHumanNote, self._TaintedNote))
        try:
            woken = await self._wake_working(
                commission_id,
                first,
                reason="delivering queued note preserved after answer",
                human=note_human,
            )
            if not woken:
                told = await self.tell(commission_id, first, human=note_human)
                if not told:
                    logger.error(
                        "could not hand off preserved note for commission %s after retries exhausted",
                        commission_id,
                    )
        except asyncio.CancelledError:
            self._notes[commission_id] = [first, *self._notes.get(commission_id, [])]
            raise
        except Exception:  # noqa: BLE001 - preserve note and log explicit delivery failure
            self._notes[commission_id] = [first, *self._notes.get(commission_id, [])]
            logger.error("handing off preserved note for commission %s failed", commission_id, exc_info=True)

    async def _retry_steered_notes(self, commission_id: str, session: _Session) -> None:
        """Retry steering queued notes whose delivery failed after an answer prompt succeeded."""
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        for delay in REST_LOOK_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if self._closed or not self._notes.get(commission_id):
                if not session.unloaded_for_wait:
                    session.keep_notes = False
                return
            if self._sessions.get(commission_id) is not session or session.closing:
                if self._sessions.get(commission_id) is None:
                    await self._handoff_preserved_notes(commission_id)
                return
            if await self._drain_steered_notes(commission_id, session):
                return
        if self._closed or not self._notes.get(commission_id):
            return
        if self._sessions.get(commission_id) is session and not session.closing:
            try:
                await self._close_session(session)
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - release broken handle and hand off explicitly
                logger.warning("closing session %s after note retry exhaustion failed", commission_id, exc_info=True)
                await self._release(commission_id)
        if self._sessions.get(commission_id) is None:
            await self._handoff_preserved_notes(commission_id)

    async def _answer_untaken(
        self,
        commission_id: str,
        text: str,
        *,
        release_claim: Callable[[], None] | None = None,
    ) -> None:
        """Take a commission up again with an answer its session closed before taking.

        The answer moved it to ``working``; it goes back to waiting for that
        answer, which then takes it up again as an answer to a closed session does.
        The commission was claimed for this answer when its session closed.
        """
        try:
            moved = await self._ledger.transition(
                commission_id,
                "waiting_user",
                reason="its session closed before it took the answer",
                # (From where the answer moved it to: a queued one is asked about by ``_ask_beside`` alone.)
                only_from=("working",),
            )
            if (
                moved.applied
                and not await self._take_up_again(commission_id, text, same_round=True)
                and self._closed
            ):
                # Shutting down began while the status was written: nothing will
                # take the answer up, and neither the queue nor the sessions hold
                # it for shutting down to end. It ends here, as they do.
                await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
        finally:
            if release_claim is not None:
                release_claim()
            elif not self._answering_closed_refs.get(commission_id):
                self._answering_closed.discard(commission_id)

    # Returns the limit the user set on the page about the runtime, in
    # tokens, or None while the setting of the build holds
    # (``usage_limit.UsageLimitStore.get``). Set by the host; a manager
    # made without one goes by the setting.
    usage_limit_of: Callable[[], Awaitable[int | None]] | None = None

    # -- shutdown ---------------------------------------------------------

    async def shutdown(self) -> None:
        """Stop the runtime and every session. Commissions under way end as failed."""
        from config.nekopower_settings import TURNS_OWED_CLOSE_WAIT_SECONDS

        self._closed = True
        for session_id in list(self._idle_timers):
            self._drop_idle_timer(session_id)
        for cid in list(self._wait_unload_timers):
            self._cancel_wait_unload(cid)
        for cid in list(getattr(self, "_doing_pending_timers", ())):
            self._clear_doing_state(cid)
        for ask_id, waiter in list(self._ephemeral_waiters.items()):
            self._ephemeral_waiters.pop(ask_id, None)
            if not waiter.done():
                waiter.set_result(
                    {"ask_id": ask_id, "text": "", "needs_disk": False, "cancelled": True, "error": "shutting down"}
                )
        self._graceful_wind_up.clear()
        for commission_id in list(self._asking_beside):
            # Nobody answers what was asked of a queued commission any more: it ends with the others that are queued.
            self._withdraw_beside(commission_id, "closed")
        # What is being landed, checked or watched for git worktrees: stopped (a landing cut off
        # puts back what it began to write). The worktrees stay, for the next process to go through.
        await self._stop_tree_work()
        for session_id, waiting in list(self._forks.items()):
            if not waiting.done():
                # The runtime may write the copy all the same. Removed when
                # it says it has, like the others nobody waits for any
                # more, or below once the runtimes are stopped.
                self._forks_given_up[session_id] = self._fork_dirs[session_id]
                waiting.set_exception(ForkRefused("the host is shutting down"))
        # Before the commissions under way are ended below: what their
        # sessions took is on record as taken by then, and is not handed
        # over a second time by the next process.
        await self._settle_at_close(TURNS_OWED_CLOSE_WAIT_SECONDS)
        queued = list(self._queue)
        self._queue.clear()
        self._queued_wanted.clear()
        self._queued_ready.clear()
        self._deferred_queued.clear()

        async def recorded(what: str, step: Callable[[], Awaitable[Any]]) -> None:
            # How the commissions under way end is written to the ledger.
            # Where that fails (it cannot be read or written this moment)
            # the rest of shutting down is done all the same: the runtimes
            # are closed, the events handled, what is owed written. What
            # is left unwritten is as a process that went away leaves it,
            # and is put right by the next (``Ledger._reconcile``): what
            # was at work is failed, what rests is left to rest.
            try:
                await step()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - shutting down goes on regardless
                logger.warning("writing down %s as the host shuts down failed", what, exc_info=True)

        async def fail_queued() -> None:
            for commission_id in queued:
                self._resume.pop(commission_id, None)
                # PR recovery can park a queued commission before this list is drained.
                await self._ledger.transition(
                    commission_id, "failed", reason=_SHUT_DOWN_REASON, only_from=UNDER_WAY_STATUSES,
                )

        async def fail_open(commission_id: str) -> None:
            commission = await self._ledger.get(commission_id)
            if commission is not None and commission.resting:
                # It came to rest and its session is on its way out of the
                # runtime: nobody is at work on it. It rests on, and what it
                # waits for wakes it in the next process.
                return
            await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)

        async def fail_closed() -> None:
            # A parent whose idle session was closed while its task agents
            # worked holds no session and is in no queue, yet is this host's
            # and under way. (With no runtime ever started there is none, and
            # the ledger is not opened for nothing.)
            for item in await self._ledger.select(statuses={"working"}):
                if (
                    item.route == "task_agent"
                    and item.host_instance == self._ledger.instance
                    and item.id not in self._sessions
                    # One that rests is not under way in this process: what
                    # it waits for is on record and wakes it in the next.
                    and not item.resting
                ):
                    await self._ledger.transition(item.id, "failed", reason=_SHUT_DOWN_REASON)

        await recorded("that what was queued failed", fail_queued)
        if self._starting:
            # Sessions on their way in are let in, so they are closed with the rest.
            _done, pending = await asyncio.wait(list(self._starting), timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS)
            for task in pending:
                task.cancel()
            if pending:
                # A cancelled start may still be settling a SQLite transaction.
                # _starting owns it until completion, even if the grace period expires.
                await asyncio.wait(pending, timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS)
        if self._merges:
            # A merge that is under way is gone through to the end, and not cancelled: its
            # record may be written already, and what waits here goes with it.
            # (However long that takes: a short transaction and what follows it here, and a
            # ledger closed under it would leave what waits here apart from the record.)
            await asyncio.wait(list(self._merges))
        if self._fork_records:
            # Copies that are being put on record: waited for as long as
            # a start is, and left to go on after that. A ledger that is
            # closed before it got to one has it fail, and what was
            # written of that copy is removed.
            await asyncio.wait(list(self._fork_records), timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS)
        # Recorded first: what the closing sessions still say must not turn a
        # commission nobody stopped into a stopped one. Each by itself: one
        # that cannot be read does not leave the others unrecorded.
        for commission_id in list(self._sessions):
            await recorded("that a commission under way failed", lambda commission_id=commission_id: fail_open(commission_id))
        if self._runtimes.started:
            await recorded("that what waited for task agents failed", fail_closed)
        for _name, runtime in self._runtimes.take_all():
            try:
                await runtime.shutdown()
            except Exception:  # noqa: BLE001 - shutting down goes on regardless
                logger.exception("shutting the runtime down failed")
        # What the runtimes said as they stopped is handled before the
        # sessions are let go and nobody listens any more, a bounded while:
        # the ends of the turns that were under way are among it (let go
        # first, the end of a turn would find no session, and the senders
        # of the notes it took no word), and what the last requests used,
        # which would be on no account.
        await self._caught_up(within=max(_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS, TURNS_OWED_CLOSE_WAIT_SECONDS))
        # Copies nobody waited for any more, of which no runtime said what
        # became of them before it stopped: they are on no record, and
        # nothing would ever come by them to remove them. No runtime
        # writes them from here on. (One that is on record stays: it was
        # waited for, and is not among these.) Each is seen to be gone,
        # and tried again a few times when it is not: nothing comes by
        # after this (``_remove_fork_dir``).
        given_up, self._forks_given_up = self._forks_given_up, {}
        if given_up:
            await asyncio.gather(
                *(self._remove_fork_dir(session_id, target) for session_id, target in given_up.items())
            )
        if self._idle_over:
            # Sessions the host had open by itself that are being given
            # back: each waits for its runtime no longer than this, and
            # then does what is left (the gateway's token taken back, the
            # ledger told). Waited for, so that the ledger is still open.
            await asyncio.wait(
                list(self._idle_over.values()),
                timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS + _task_agents_facade._SERVICE_CLOSE_POLL_SECONDS,
            )
        pump, self._pump = self._pump, None
        if pump is not None:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        # Before the sessions are let go: what they took and nobody was
        # told of is with them, including any remaining ``taken`` / refusal
        # taint events still queued when the pump stopped.
        self._owe_what_is_left()
        # Flush all unpersisted session taint (including writes cancelled on
        # shutdown and inputs confirmed in ``_owe_what_is_left``) before the
        # ledger closes so restarts never lose confirmed taint.
        for sid, pending_gen in list(self._unpersisted_tainted_sessions.items()):
            await self._persist_session_taint(sid, True, gen=pending_gen)
        for commission_id, session in list(self._sessions.items()):
            if session.pr_repair is not None:
                await self._record_pr_repair_delivery(session.pr_repair)
            self._discard(commission_id)
        # Receipts and file cleanup share a grace period. A stalled worker keeps
        # its record or file claim while the rest of shutdown can proceed.
        settling = set(self._control_settlements)
        if self._read_corrections:
            async def correct_reads() -> None:
                # One SQLite writer can drain these without spawning a task per row.
                for correction in list(self._read_corrections.values()):
                    await self._correct_undelivered_read(*correction)
            settling.add(self._spawn(correct_reads()))
        self._held_by.clear()
        self._voice_dispatched.clear()
        self._also_new_context.clear()
        desk = getattr(self, "plugin_desk", None)
        if desk is not None:
            desk.forget_all()
        unused_copies, self._unused_ask_copies = self._unused_ask_copies, {}
        for copy in unused_copies.values():
            settling.add(self._spawn(recorded("unused question copy " + copy.id, lambda copy=copy: self._discard_copy(copy))))
        if settling:
            await asyncio.wait(settling, timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS)
        self._unsubscribe()
        # And once more, now that no run ends any more: the sessions that
        # were closed above ended their turns meanwhile, and one whose word
        # to the senders of its notes could not be written then is owed
        # since. (Nothing else writes it: the loop that tries again ended
        # with the host.) The ledger is closed after this.
        await self._settle_at_close(TURNS_OWED_CLOSE_WAIT_SECONDS)
        # Likewise what requests used that the ledger did not take.
        await self._settle_usage()
        # The PR watcher has stopped, and the ledger is still open for a final retry.
        await self._flush_pr_repair_heads()

    def _owe_what_is_left(self) -> None:
        """Keep, as the host shuts down, what the senders of notes are still to be told of.

        Whoever handles the events is stopped by now. In the order it
        all came: first the end of a run that was being acted on when
        that stopped (the ledger did not answer), which is earlier than
        anything still in the queue; then what was not got to, looked at
        for this alone: that a text was taken, and what a run ended on;
        last every session whose run was never seen to end, which took
        what it took all the same. Out of that order, what the runtime
        said as it closed a session (an end with no words, of all the
        session took) would be told in place of what its run came to.
        All of it is kept where ``_settle_at_close`` writes it; a note
        that was taken is not handed over again by the next process, so
        its sender would otherwise hear nothing.
        """
        for session in list(self._sessions.values()):
            ending, session.ending = session.ending, None
            if ending is not None:
                self._owe_end(session, ending)
        while True:
            try:
                event = self._events.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._events.task_done()
            session = self._sessions.get(self._held_by.get(str(event.get("session_id") or ""), ""))
            if session is None:
                continue
            number = _number(event.get("inputs"))
            if event.get("type") == "error":
                # A text was refused: those sent after it move up by one,
                # as where this is acted on as it comes (``_handle``), so
                # that what is said to be taken next is taken for the right
                # one. What the refused text brought stays on record as on
                # its way, which the next process puts right.
                if event.get("command") in ("prompt", "steer", "follow_up", "redirect") and session.sent > 0:
                    serial = _number(event.get("serial"))
                    refused_num = session.numbered.get(serial) if serial is not None else session.sent
                    if refused_num is not None:
                        self._withdraw_pending_space(session.commission_id, refused_num)
                receipt = _refused_answer(session, event)
                if receipt is not None:
                    self._settle_call_soon(receipt[0], "failed")
                _refusal(session, event)
            elif event.get("type") == "taken" and number is not None:
                self._commit_pending_input_taint(session.commission_id, number)
                self._pr_repair_prompt_taken(session, number)
                receipt = session.answer_receipts.pop(number, None)
                if receipt is not None:
                    self._settle_call_soon(receipt[0], "completed")
                wakes = session.handed.pop(number, None)
                if wakes:
                    self._unconfirmed.update(wakes)
                    told = _ended_as(session, event, number) if event.get("late") is True else None
                    if told is not None:
                        # Taken by a run that is over: owed as that run was
                        # told of, and not left to the end of a later one.
                        self._turns_owed.append((session.commission_id, *told, wakes, sorted(self._unconfirmed)))
                    else:
                        session.took.setdefault(number, []).extend(wakes)
            elif event.get("type") == "tool_end":
                self._finish_control_event(session, event)
            elif event.get("type") == "ended":
                self._owe_end(session, event)
        for session in list(self._sessions.values()):
            # What it took in a run that was not seen to end: told with how
            # the commission stands.
            self._owe_turn(session, "", None)

    def _owe_end(self, session: _Session, event: dict[str, Any]) -> None:
        """Keep, as the host shuts down, what the end of a run tells the senders of the notes it took.

        And how it ended (``_end_kept``): a text that is said, in what
        was not got to after it, to have been taken by that run is owed
        as this run was told of, and not left to the end of a later one.
        """
        self._end_kept(session, event)
        self._owe_turn(session, str(event.get("text") or ""), _number(event.get("inputs")))

    async def _settle_at_close(self, within: float) -> None:
        """Write what turns that are over still owe as the host shuts down, for ``within`` seconds at the most."""
        loop = asyncio.get_running_loop()
        # One limit for both steps below.
        limit = loop.time() + within
        returning, self._returning = self._returning, None
        if returning is not None and not returning.done():
            # The loop that tries again ends with the host. Stopped here,
            # and waited for: this moment it may hold what a turn owes
            # (taken out of what is kept for as long as the ledger is
            # asked), which it puts back as it is cancelled. Left to
            # itself it would sit out its pause among what shutting down
            # waits for, and what it holds would be seen by nobody.
            returning.cancel()
            await asyncio.wait({returning}, timeout=max(0.0, limit - loop.time()))
        if self._turns_owed or self._unconfirmed:
            # Tried once more, a bounded while, with the ledger still open:
            # the notes were taken and are not handed over anew, so what
            # is not written now is told to nobody (a sender that still
            # waits is told, when its wait is up, that no word came).
            try:
                await asyncio.wait_for(self._settle_owed(), max(0.0, limit - loop.time()))
            except asyncio.TimeoutError:
                logger.warning("what turns that are over still owe could not be written in time as the host shuts down")

    async def forks_settled(self) -> None:
        """Wait for what is still being done about copies once the ledger is closed, for no longer than that takes.

        A copy whose record was being written when the host shut down
        is left to go on (``shutdown``). With the ledger closed its
        record fails, and what was written of it is removed, tried
        again a few times (``_remove_fork_dir``). The process may end
        right after the host has shut down, and would cut that off:
        so whoever closes the ledger waits here, for as long as a
        start gets and the tries take.
        """
        if self._fork_records:
            await asyncio.wait(
                list(self._fork_records),
                timeout=_task_agents_facade._SHUTDOWN_START_WAIT_SECONDS + _FORK_REMOVE_RETRIES * _task_agents_facade._FORK_REMOVE_RETRY_SECONDS,
            )
