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


"""``TaskAgentManager`` assembly, runtime/dialogue hooks, taint tracking, and shutdown.

``__init__`` is the single home of every instance attribute (locks,
session tables, queues, caches, flags); the ten domain mixins
contribute methods only.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
from collections import Counter, deque
from collections.abc import (
    Awaitable,
    Callable,
    Sequence,
)
from pathlib import Path
from typing import Any

from nekopower.host import call_audit
from nekopower.host.capabilities import CapabilityRegistry
from nekopower.host.execution_audit import ExecutionAudit
from nekopower.host.ledger import (
    SESSION_KIND_OUTSIDE,
    UNDER_WAY_STATUSES,
    Commission,
    Ledger,
    Session,
    extract_capability_target,
    is_external_taint_tool,
)
from nekopower.host.paths import HostPaths
from nekopower.host.permissions import (
    DENIED_BY_SETTINGS,
    PermissionDecision,
    PermissionGate,
    SessionActionScope,
)
from nekopower.host.plugin_runs import PluginRunner
from nekopower.host.preferences import PreferenceStore
from nekopower.host.reports import Reporter
from nekopower.runtime_drivers import InstalledRuntimeDriver, RuntimeCapabilities
from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH, Destination, Runtimes, unfit_for
from nekopower.host.tree_work import TreeWork
from nekopower import TASK_CONTROL_TOOLS
from .lifecycle import RefCountFence
from .types import (
    logger,
    _FORK_REMOVE_RETRIES,
    _REACHED,
    _THEN,
    _NEXT,
    _CAUGHT_UP_SECONDS,
    _SHUT_DOWN_REASON,
    _OwedRow,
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
    _Session,
    _number,
    _reached,
    _ended_as,
    default_runtime_factory,
)
from .idle_compact import IdleCompactMixin
from .billing_usage import BillingUsageMixin
from .callbacks import CallbacksMixin
from .forks_beside import ForksBesideMixin
from .messaging import MessagingMixin
from .delegation import DelegationMixin
from .partner_work import PartnerWorkMixin
from .opening import OpeningMixin
from .scheduling import SchedulingMixin
from .runtime_events import RuntimeEventsMixin
from .steering import SteeringMixin
from .untold import Untold, Word, withdrawn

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
    PartnerWorkMixin,
    OpeningMixin,
    SchedulingMixin,
    RuntimeEventsMixin,
    SteeringMixin,
    TreeWork,
):
    """Runs task agents for commissions. See the module docstring.

    What it does about the git worktrees members of a project work in,
    and about a leader's team, is in ``tree_work.py`` (``TreeWork``).
    """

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
        runtime_drivers: Sequence[InstalledRuntimeDriver] = (),
        default_runtime: Callable[[], str] | None = None,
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
        # Task agents being started by a tool call that waits for the start, each with why the
        # runtime it was to run in did not take it once that is known (``_start_child``).
        self._starts_awaited: dict[str, str] = {}
        self._stopped_while_settling: set[str] = set()
        # Submissions settling their filing order against a free session's queue.
        self._ordering_for_queue: dict[str, int] = {}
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
        # Reads on a session the user has in another program before a task agent goes on in it (``OutsideSessions.ready``).
        self.outside_ready: Callable[[str], Awaitable[None]] | None = None
        # Which account of a runtime a session works with that was made for none (``FamiliarAccounts.default``).
        self.default_account_of: Callable[[str], Awaitable[str]] | None = None
        self._enabled = enabled
        self._max_concurrent = max_concurrent
        self._lessons: LessonSink = lessons or space or LedgerLessonSink(ledger)
        # Construction stays lazy. Keep the legacy installation/factory inputs
        # for embedders that construct TaskAgentManager without a service.
        self._runtimes = Runtimes(
            on_event=self._on_runtime_event,
            callbacks=self._callbacks,
            builtin_factory=runtime_factory,
            drivers=runtime_drivers,
            default=default_runtime,
            dsh=dsh,
            dsh_factory=dsh_runtime_factory,
        )
        self._sessions: dict[str, _Session] = {}
        # The journal of the sessions (``nekopower.host.journal``): where the whole of a long text is
        # kept, where each session keeps it, and whoever is told what is said as it is said (a
        # ``journal.stream.Hub``, set by whoever shows it; None while nobody does).
        from nekopower.host.journal.fulltext import FullTexts

        self.journal_texts = FullTexts()
        self._journal_dirs: dict[str, Any] = {}
        self.journal_hub: Any = None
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
        # Where those that were queued as they were handed over stand in the
        # order the ledger took commissions in (``_queue_as_filed``).
        self._filed: dict[str, int] = {}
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
        # What is to be said to commissions and is not known to have reached them: the index of the rows
        # of the ledger that wait (``untold.py``).
        self._untold = Untold()
        # What became of rows that wait to be written so (``_write_settled``): of each its state, why, and
        # the session that has it.
        self._settles: dict[int, tuple[str, str, str | None]] = {}
        # What the user is taking back this moment (``take_back``): not read back in from the ledger meanwhile. Of a
        # commission that is taken up again, with that one: it may have nothing left to go on with, and is not started
        # until that is known (``_start_next``). Else with "".
        self._taking_back: dict[Word, str] = {}
        # Each such request under way, by its commission and the row: asked for once more meanwhile, it is the same one.
        self._takes_back: dict[tuple[str, int], asyncio.Task[bool]] = {}
        # What a commission's task agent reported done while more was to be said to it, and nobody was told yet, as
        # the ledger has it (``commissions.reported``): told with how the commission ends (``_end``). (Of one that was
        # started by this process: that reads it in, ``_reported_before``. Of any other only the ledger has it.)
        self._reported: dict[str, dict[str, Any]] = {}
        # How many results of task agents it started a commission is still to be told that could not be put on record yet.
        self._results_to_come: Counter[str] = Counter()
        # What is to be said to a commission and is being put on record this moment (``_put_down``), which is among what
        # waits (``_untold``) only once it is: done with that, whichever way.
        self._being_put_down: dict[str, set[asyncio.Future[None]]] = {}
        # And how often a row was turned away in all, where it does not say so yet.
        self._refusals: dict[int, int] = {}
        # Those queued that were begun before, and go on from where their transcript ends.
        self._again: set[str] = set()
        # Commissions whose task agent is being started again right now.
        self._taking_up: set[str] = set()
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
        # What else the ledger did not take and nobody comes back to, by the commission (or whatever its row is of) and
        # what is said of it (``_put_down_at_last``): of each the last. Written by the same task that tries again.
        self._rows_owed: dict[tuple[str, Any], _OwedRow] = {}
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
        # The commissions in a runtime that does not report its tokens for which the user allowed
        # no more time or messages: of each alone (``_cb_budget_work``).
        self._refused_work: set[str] = set()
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
        # Subagents currently winding up under interrupt_agent(graceful=True), each with how many
        # requests it has left for that, from when it has the word to (``_Session.wind_up_notice``).
        self._graceful_wind_up: dict[str, int] = {}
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
        # In-flight external tool calls per commission (taint is applied on non-error tool_end).
        self._pending_external_calls: dict[str, dict[str, tuple[str, str]]] = {}
        # Active working directory per commission for resolving relative read paths.
        self._session_workdirs: dict[str, str] = {}
        # Space overflow entry keys already prefetched per session to avoid cross-commission repeats.
        self._prefetched_by_session: dict[str, set[str]] = {}
        # Overflow entry map from each session's active system prompt snapshot (used on snapshot reuse).
        self._snapshot_overflow_by_session: dict[str, dict[str, set[str]]] = {}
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
    def _builtin_runtime(self) -> Any:
        """The built-in runtime, if it was created."""
        return self._runtimes.get(RUNTIME_BUILTIN)

    def _runtime_of(self, session: _Session) -> Any:
        """Return the runtime a session is in, or None.

        A session that was not started anywhere yet is spoken of to the
        built-in runtime, as far as that was created: it answers that it
        does not know the session, which is what the caller acts on.
        """
        return session.runtime if session.runtime is not None else self._builtin_runtime

    def runtime_names(self) -> tuple[str, ...]:
        """Return every runtime this host knows, the built-in one first, installed or not."""
        return self._runtimes.names()

    def runtime_capabilities(self, name: str) -> RuntimeCapabilities:
        """Return what a runtime can do."""
        return self._runtimes.capabilities(name)

    def last_error_of(self, name: str) -> str | None:
        """Why a runtime could not be used the last time a commission was to run in it, if it could not."""
        return self._runtimes.last_error_of(name)

    def sessions_in(self, runtime_name: str) -> list[str]:
        """Return the commissions whose sessions are in a runtime right now."""
        return [session.commission_id for session in self._sessions.values() if session.runtime_name == runtime_name]

    def runtime_instance(self, name: str) -> Any:
        """A runtime itself, if it was created and not ended since."""
        return self._runtimes.get(name)

    async def stop_runtime(self, name: str, then: Any = None, *, clear: Any = None) -> bool:
        """End an optional runtime and its processes, unless a session is in it. Returns whether it is stopped.

        For removing it or installing it anew: its program cannot be
        replaced while it runs. ``then`` (a coroutine function) does that,
        and no commission starts the runtime until it is done. With ``clear``
        (one as well, which stops what is at work in it) it is ended whoever
        is in it: their sessions are closed, and go on when they are taken up
        again. Raises ``KeyError`` for a runtime this host does not know.
        """
        return await self._runtimes.retire(name, lambda: bool(self.sessions_in(name)), then, clear=clear)

    # The same for dsh by its name, for the console's routes about it.

    @property
    def dsh_error(self) -> str | None:
        return self.last_error_of(RUNTIME_DSH)

    @property
    def dsh_runtime(self) -> Any:
        return self.runtime_instance(RUNTIME_DSH)

    async def stop_dsh(self, then: Any = None, *, clear: Any = None) -> bool:
        return await self.stop_runtime(RUNTIME_DSH, then, clear=clear)

    async def runtime_refusal(
        self, name: str, *, preset: str, project: str | None = None, starter: Session | None = None,
        partner: bool = False,
    ) -> str | None:
        """Return why a new session of a preset cannot be asked to run in a runtime; None where it can.

        One of ``runtimes.RUNTIME_REFUSALS``, told to whoever names the
        runtime at the moment it is named, and not found out by the
        commission later. ``starter`` is the session of the task agent that
        starts it, whose model it may take; as a ``partner`` (``partner_work.py``)
        it works on the model that runtime has. Whether the runtime comes up, and
        takes the model, is only known once a commission starts in it.
        """
        if name == RUNTIME_BUILTIN:
            return None
        driver = self._runtimes.driver_for(name)
        if driver is None:
            return "runtime_unknown"
        if not await asyncio.to_thread(driver.installed):
            return "runtime_not_installed"

        async def inherited() -> Any:
            return await self.session_model(starter, record=False) if starter is not None else None

        template = await asyncio.to_thread(self.templates.resolve, preset, project)
        choice = await self.role_models.choose(preset, project, inherited)
        return unfit_for(self._runtimes.capabilities(name), template, own_model=not choice.agent and not partner)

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
            partner_start=self._cb_partner_start,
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
                        or self._tainted_on_its_way(commission_id)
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
        begun: bool,
        still_wanted: Callable[[], bool] | None,
        still_ready: Callable[[], bool] | None,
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
        if begun:
            self._again.add(commission_id)
        self._deferred_queued.add(commission_id)
        if commission_id not in self._queue:
            self._queue.appendleft(commission_id)
        if self._on_deferred_queue is not None:
            self._on_deferred_queue()
        return True

    def _kick_waker(self) -> None:
        if self._waker is not None:
            self._waker.kick()

    async def _destination_of(
        self, commission: Commission, kept: Session, template: Any, begun_in: str | None
    ) -> Destination:
        """Settle which runtime a commission's session is to be opened in, and by what (``Runtimes.destination``).

        ``begun_in`` is the runtime that holds what was said in it. Asked for
        by name is the runtime the session was made for, and, where whoever
        made it named none, the one its preset names.
        """
        if kept.kind == SESSION_KIND_OUTSIDE:
            # The user goes on with it where it is, however much was done in it from here: nothing takes that one's place.
            return Destination(str(kept.wanted_runtime or kept.runtime or begun_in), "asked")
        parent_runtime = None
        if commission.parent_id is not None:
            # Where the task agent that started it runs: told by the ledger,
            # since that one's session may have been closed meanwhile.
            parent = await self._ledger.get(commission.parent_id)
            parent_runtime = parent.runtime if parent is not None else None
        return await self._runtimes.destination(
            begun_in=begun_in, asked=kept.wanted_runtime or template.runtime, parent_runtime=parent_runtime,
        )

    async def _choose_runtime(self, model: Any, where: Destination) -> tuple[str, Any, str | None]:
        """Return the runtime a commission's task agent is started in, ready for it; see ``Runtimes.choose``.

        Its name, the runtime, and, when it is not the one it was to run in
        and something is lost by that, why.
        """
        chosen = await self._runtimes.choose(model, where)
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

    async def resolve_dialogue_model(
        self,
        session: Session,
        *,
        max_output_tokens: int,
        request_timeout_seconds: float,
    ) -> tuple[Any, bool, dict[str, Any]]:
        """Resolve a bounded ``ModelConfig`` for a messenger dialogue session.

        Returns ``(model_config_or_none, is_free, session_model_columns)``.
        Routes through ``session_model(session, record=True)`` so per-session
        model overrides (``set_model``) and previously
        settled model identities are honored consistently across turns without
        exposing ``conversation``/``vision`` tiers to third-party plugins.
        """
        choice = await self.session_model(session, record=True)
        if choice.config is None:
            return None, bool(choice.free), {}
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

    async def dialogue_model_capabilities(self, session: Session | None) -> dict[str, Any]:
        """Return read-only readiness, image-input capability, and billing status for a Messenger session."""
        if session is not None:
            choice = await self.session_model(session, record=False)
        else:
            choice = await self._new_session_model("messenger")
        if choice.config is None:
            return {
                "ready": False,
                "supports_images": False,
                "free": False,
                "custom_slot": False,
                "reason": "agent_api_not_ready",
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
        duration_ms: int | None = None,
        first_output_ms: int | None = None,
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
        self._note_request_of_session(
            session_id,
            {
                "input": input_tokens,
                "output": output_tokens,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "context_tokens": context_tokens or 0,
                "summary": summary,
                "fallback": fallback,
                "prefix_changed": prefix_changed,
                "request_started_at": request_started_at,
                "duration_ms": duration_ms,
                "first_output_ms": first_output_ms,
                "model": resolved_model,
            },
        )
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
                do_next = event.get(_NEXT)
                if do_next is not None:
                    await do_next()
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

    async def _reach(self, reached: "asyncio.Future[None] | None", within: float | None = _CAUGHT_UP_SECONDS) -> None:
        """Wait until a mark is reached, and no longer than a moment (``within`` None: however long that takes)."""
        if reached is None:
            return
        try:
            await asyncio.wait_for(reached, within)
        except asyncio.TimeoutError:
            logger.warning("the runtime's events were not caught up with in time; going on")

    async def _caught_up(self, within: float | None = _CAUGHT_UP_SECONDS) -> None:
        """Wait until what the runtimes have said up to now is handled, and no longer than a moment (``within`` None: however long that takes).

        For a callback of a session whose answer depends on what the
        session said just before: a runtime's events are handled one at a
        time, in a task of their own, and a callback is not one of them.
        Unlike ``settle`` this does not wait for what is said meanwhile.
        """
        await self._reach(self._mark(), within)

    # Returns the limit the user set on the page about the runtime, in
    # tokens, or None while the setting of the build holds
    # (``usage_limit.UsageLimitStore.get``). Set by the host; a manager
    # made without one goes by the setting.
    usage_limit_of: Callable[[], Awaitable[int | None]] | None = None
    # Likewise the limits of time and messages the user set, by name, for a runtime that
    # reports no tokens (``work_limit.WorkLimitStore.get``).
    work_limits_of: Callable[[], Awaitable[dict[str, int]]] | None = None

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
                self._again.discard(commission_id)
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
            self._note_what_became(session, event)
            if event.get("type") == "error":
                # A text was refused: those sent after it move up by one,
                # as where this is acted on as it comes (``_handle``), so
                # that what is said to be taken next is taken for the right
                # one. What the refused text brought stays on record as on
                # its way, which the next process puts right.
                self._text_refused(session, event)
            elif event.get("type") == "withdrawn" and event.get("done") is True:
                # Its runtime gave it back, and that it was taken back is not on record: it waits
                # for the next process, and nothing that was said after this is of it.
                serial = _number(event.get("serial"))
                if serial is not None:
                    withdrawn(session, serial)
            elif event.get("type") == "taken" and number is not None:
                given = self._text_taken(session, number)
                self._pr_repair_prompt_taken(session, number)
                if given is not None and given.wakes:
                    wakes, given.wakes = given.wakes, []
                    self._unconfirmed.update(wakes)
                    told = _ended_as(session, event, given) if event.get("late") is True else None
                    if told is not None:
                        # Taken by a run that is over: owed as that run was
                        # told of, and not left to the end of a later one.
                        self._turns_owed.append((session.commission_id, *told, wakes, sorted(self._unconfirmed)))
                    else:
                        given.took.extend(wakes)
            elif event.get("type") == "tool_end":
                self._finish_control_event(session, event)
            elif event.get("type") == "usage":
                # Its last requests count against what the user allowed as any do (``_settle_usage``).
                self._owe(*self._used(session.session_id, session.commission_id, event))
            elif event.get("type") in ("work", "context"):
                self._owe_row(*self._told_of_itself(session, event))
            elif event.get("type") == "ended":
                reached = _reached(event)
                if reached is not None:
                    self._mark_what_it_has(session, reached)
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
        if self._turns_owed or self._unconfirmed or self._settles or self._refusals or self._rows_owed:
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
