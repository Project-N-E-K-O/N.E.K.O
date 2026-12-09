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

"""Shared constants, data types, helpers, and package logger for ``nekopower.host.task_agents``.

Re-exported from ``nekopower.host.task_agents.__init__`` for backwards
compatibility.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import threading
import unicodedata
from bisect import bisect_left
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from nekopower.host import call_audit
from nekopower.host.ledger import ACTIVE_STATUSES, Commission, Ledger
from nekopower.host.paths import DSH_SESSION_NAME, TRANSCRIPT_NAMES
from nekopower.host.permissions import DENIED_BY_SETTINGS
from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH

if TYPE_CHECKING:
    from nekopower.host.task_agents.manager import TaskAgentManager
    from nekopower.host.tree_work import _PRRepairStart

logger = logging.getLogger("nekopower.host.task_agents")

LEAD_NAME = "lead"
_VOICE_ASR_TOLERANCE_NOTE = (
    "[Voice-transcribed request: minor homophones or missing punctuation may come from "
    "speech recognition; infer intended local paths or commands carefully.]"
)
WEB_SEARCH_PLUGIN_ID = "web_search"
WEB_SEARCH_ENTRY_ID = "search"
_WEB_SEARCH_PARALLEL = 3
_SHUTDOWN_START_WAIT_SECONDS = 5.0
# How long a runtime gets to say that a session the host had open by itself
# is closed before that is noted in the log; it is waited for all the same
# while the host is up, and whether it still is is looked at this often.
_SERVICE_CLOSE_SECONDS = 15.0
_SERVICE_CLOSE_POLL_SECONDS = 1.0
# How long a commission waits for a session the host has open by itself to
# be given back, before it fails with that as its reason.
_SERVICE_HANDOVER_SECONDS = 30.0
# How often, and how far apart, the directory of a copy that came to nothing
# is tried again when it could not be removed and the host is shutting down.
_FORK_REMOVE_RETRIES = 3
_FORK_REMOVE_RETRY_SECONDS = 1.0
_SESSION_NOT_GIVEN_BACK = (
    "its session is still being closed after the host had it open to sum it up; "
    "it can be handed in again in a moment"
)
# The key of what is put among the runtimes' events to learn when they are
# caught up with (``_caught_up``), and how long that is waited for.
_REACHED = "nekopower/reached"
# What is to be done at that point, by whoever handles the events.
_THEN = "nekopower/then"
_CAUGHT_UP_SECONDS = 10.0
_SHUT_DOWN_REASON = "the host was shut down"
# She reads them when she asks how the commission went: they name no period,
# price or plan (``TASK_AGENT_FAILED_WHY``). The first is before a task agent
# was ever at work on the commission, the second once one was (in this run,
# or in an earlier one it is taken up again after).
_QUOTA_REASON = "the task agent's model ran out of quota"
_QUOTA_RUN_REASON = "the task agent's model ran out of quota partway through"
# Failures of the host's own that she is not woken for and that nothing shows.
_QUIET_FAILURES = ("quota", "quota_run")
_STOPPED_MEANWHILE_REASON = "stopped while it was being taken up again"
_WOKEN_REASON = "it rested; what it waited for takes it up again"
_ASK_NOT_HANDED_OVER_REASON = "the question could not be handed to the copy that was to answer it"
_ASK_NOT_ASKED_REASON = "not asked after all"
# The task agents a stopped commission started that ``abort`` stops with it:
# those under way, and those stopped already, whose closing may have failed.
# Not those that ended otherwise: their sessions are theirs to keep.
_STOPPABLE_CHILD_STATUSES = ACTIVE_STATUSES | {"cancelled"}
# Tools a task agent that another task agent started is not offered: it
# starts none itself, writes to no other session (and asks none anything),
# hands its result back when its part is done instead of waiting to be
# woken, and proposes no change to who works on a project (``staff``, a
# group of ``more_tools``), nor starts or changes the plugins of a project
# (``plugins``, another group). The same holds for a copy of a session that
# answers a question (``_cb_session_ask``), which is started under the one
# that asked. What it keeps of ``more_tools`` is what finds and reads other
# sessions. (Without ``subagent`` it has none of what looks after task
# agents, and it says nothing to the one that started it before it hands
# back: one result, at the end.)
_CHILD_DISABLED_TOOLS = ("subagent", "message_session", "schedule_wake", "ask_session", "cron", "staff", "plugins")
# How many copies of copies are followed back to the session they began with,
# to open a copy by that one's preset.
_COPY_CHAIN_MAX = 8
# Among how many of a commission's first events the preset it was started
# with is looked for: it is put on record right after the one that files it.
_PRESET_ON_RECORD_WITHIN = 8
# How long what is to be handed to a session waits for that session's
# runtime to have closed it, when it is closing this moment.
_CLOSING_RETRY_SECONDS = 1.0
# The kinds of session another session discovers and reads: the leader and
# the members of a project, and the session of a commission of no project.
# Private ``dialogue`` sessions are deliberately excluded so generic
# ``list_sessions`` / ``read_session`` cannot discover or leak DM/channel
# transcripts. A session of any other kind is somebody's helper or a fork copy.
_ADDRESSED_KINDS = ("project", "line", "single")
# The kinds of session that may receive cross-session notes (write-only) or
# undergo explicitly gated ``ask_session`` routing.
_NOTE_TARGET_KINDS = (*_ADDRESSED_KINDS, "dialogue")
# How many sessions' last requests are kept before those too old to matter
# are let go of (``TaskAgentManager._last_request_at``).
_LAST_REQUESTS_KEPT = 64
_USAGE_REASON = "it used as many tokens as one commission may, and the user allowed no more"
# What a note or a wake that waits for a session is dropped with when the
# session has ended (``Ledger.session_alive``); said to nobody, kept on record.
_SESSION_ENDED_REASON = "its session has ended"
# The kinds of session the host sums up while they are idle: long-lived project,
# line, and dialogue sessions that are reused across commissions/turns. One-off
# ``single`` sessions, helper children, and copies are skipped because most are
# never resumed, so idle compaction would burn full-price tokens with no payoff.
_IDLE_COMPACT_KINDS = frozenset({"project", "line", "dialogue"})
# Added to what is left of the idle time when a timer came due a moment
# before the ledger had the session idle for long enough: more than the
# steps of a wall clock, so that the next look is not early again.
_IDLE_TIMER_MARGIN_SECONDS = 0.05
# A task agent started by a task agent does not wait in the queue: its parent
# keeps its own place while it waits, so with every place held by parents
# nothing would ever move.
_NO_PLACE_REASON = "no task agent place was free"
# Children that can still produce a result their parent should wait for.
_STILL_WORKING = frozenset({"queued", "working", "waiting_user"})
# The tools a session changes files with: one opened without all of them changes none
# (``Template.changes_files`` says the same of a preset). What goes through the gateway
# (``capability_call``) is not among them: see ``_note_writer``.
_CHANGING_TOOLS = frozenset({"write", "edit", "bash", "pwsh", "monitor"})
_REPORT_TO_STATUS = {"ready": "done", "blocked": "blocked", "failed": "failed"}
# The pool the screenshots of every built-in tool are counted in (``TaskAgentSpec.image_pools``).
SCREENSHOT_POOL = "builtin_screenshots"
_STATUS_TO_REPORT = {"done": "completed", "blocked": "blocked", "failed": "failed", "cancelled": "cancelled"}
_REPLY_LANGUAGES = {
    "zh": "Simplified Chinese",
    "zh-CN": "Simplified Chinese",
    "zh-TW": "Traditional Chinese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "es": "Spanish",
    "pt": "Portuguese",
}

# Returns the model endpoint for task agents as keyword arguments of
# ``nekopower.runtime.protocol.ModelConfig``, or None when none is configured.
ModelConfigProvider = Callable[[], Awaitable["dict[str, Any] | None"]]
# Builds a runtime from the event sink and the host callbacks.
RuntimeFactory = Callable[[Callable[[dict[str, Any]], None], Any], Any]


# Counts one model request of a task agent against whatever quota applies to
# its model. Returns False when no request is left; the commission then fails.
UsageMeter = Callable[[str], Awaitable[bool]]
# Records billable (non-cached input, output) tokens of one free-tier model
# response against the daily quota. Returns False once today's quota is reached.
TokenUsageMeter = Callable[[str, int, int], Awaitable[bool]]
# Checks whether today's shared free quota still has headroom before the next
# upstream turn without consuming a request unit. Returns False once exhausted.
QuotaCheck = Callable[[str], Awaitable[bool]]


def _search_queries(arguments: dict[str, Any]) -> tuple[str, ...]:
    """Return the queries of a call of the web search as the search tool hands them on: blank ones dropped, each once.

    See ``runtime.tools.web._clean_queries``: what was ruled on before a call
    is compared with what the call then brings.
    """
    queries: list[str] = []
    for query in arguments.get("queries") or []:
        text = str(query)
        if text.strip() and text not in queries:
            queries.append(text)
    return tuple(queries)


class LessonSink(Protocol):
    """Receives what ``note_lesson`` files, except ``feedback``.

    The task agent space (``space.TaskAgentSpace``) is the sink the host
    uses. A manager built without a space keeps the lessons as events of the
    commission (``LedgerLessonSink``).
    """

    async def submit(self, commission: Commission, lesson: dict[str, Any]) -> str | None:
        """Store one lesson; the returned text is told to the model."""


@dataclass(frozen=True, slots=True)
class Handover:
    """What came of handing a session what waited for it (``TaskAgentManager.hand_over``).

    ``handed``: it is with a commission, on record. ``dropped``: it never
    will be, on record with the reason. ``held``: not now; it stays as it
    was and is tried again after ``retry_in`` seconds, or sooner when
    something changes that the caller is told of.
    """

    outcome: str
    retry_in: float = 0.0


def _clock_time(timestamp: float) -> str:
    """Return a time as a task agent, or a person, is told it: local, to the minute."""
    from datetime import datetime

    return datetime.fromtimestamp(float(timestamp)).astimezone().strftime("%Y-%m-%d %H:%M")


def _until_tomorrow(now: float) -> float:
    """Return the seconds from ``now`` to a minute past the next local midnight.

    The seconds that really pass: where the clocks are changed before
    then, the two times of day are an hour more, or less, apart than
    they look.
    """
    from datetime import datetime, timedelta

    moment = datetime.fromtimestamp(float(now))
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return max(60.0, tomorrow.timestamp() - float(now))


class ForkRefused(RuntimeError):
    """A session could not be made from another by copying it; the message says why."""


class LedgerLessonSink:
    """Keeps lessons as ``lesson`` events of the commission that filed them."""

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    async def submit(self, commission: Commission, lesson: dict[str, Any]) -> str | None:
        await self._ledger.append_event(commission.id, "lesson", dict(lesson))
        return "recorded"


@dataclass(frozen=True, slots=True)
class _SessionAction:
    record: call_audit.Call
    active: Callable[[], bool]
    handing_over: asyncio.Event | None = None

    def require(self) -> None:
        if not self.active():
            self.record.status = "denied"
            raise RuntimeError(DENIED_BY_SETTINGS)


@dataclass(slots=True)
class _WorkdirHold:
    """Active working-directory cleanup hold with its own veto flag and delete lock."""

    key: str
    aliases: tuple[str, ...]
    event: asyncio.Event
    lock: threading.Lock = field(default_factory=threading.Lock)
    vetoed: bool = False


@dataclass(slots=True)
class _Beside:
    """A queued commission the user is asked about: whether another member is to do it beside the busy one it waits for (``_beside``)."""

    # The session it waits for.
    main: str
    # What the user says: resolved by the answer (``answer``), or by taking back what was
    # asked (``_withdraw_beside``). Nobody waits for it where nobody is asked.
    answer: "asyncio.Future[dict[str, Any]]"
    # Why what was asked was taken back, when it was: ``free`` (the session came free: it starts
    # there as it would have), ``stopped`` (the commission was), ``closed`` (the host shuts down).
    withdrawn: str = ""
    # Nothing starts in the session until this is seen to (``_handing_back_to``): it came free
    # meanwhile.
    held: bool = False
    # Asked of a commission that waits for no session yet (whether its project is to get a
    # leader, ``_ask_for_leader``): not taken back because a session came free.
    stays: bool = False


class _LeaderAsk(Exception):
    """A commission is not given its session yet: the user is asked first whether its project gets a leader.

    Raised where it would be placed (``_give_session``) with what the
    rule that was met returned (``families.LeaderWanted``).
    """

    def __init__(self, wanted: Any) -> None:
        super().__init__("the user is asked whether the project gets a leader")
        self.wanted = wanted


@dataclass(slots=True)
class _Session:
    """A commission's place: the session it is worked on in, open in a runtime or on its way there."""

    commission_id: str
    # The session the commission is worked on in (``ledger.Session.id``):
    # what the runtime knows it by.
    session_id: str = ""
    pr_repository: str = ""
    pr_permit: Callable[[], bool] | None = None
    # The automatic PR repair and the input number awaiting runtime acknowledgement.
    pr_repair: _PRRepairStart | None = None
    pr_repair_input: int | None = None
    # The message that opens the commission was sent to the session, and no
    # event has yet shown that the session took it.
    opening_sent: bool = False
    # The preset this start opened the session as, where the first message
    # tells the task agent that its preset was changed and no event has yet
    # shown that the session took it: on record as what it was started
    # under once one does (``_note_started_as``). None otherwise.
    started_as: str | None = None
    # Which of the texts sent to the session tells it so, by its number.
    started_as_with: int = 0
    # The model this start sends the session to (its ``model_ident``), where its row kept
    # that its task agent last ran on another (``Session.model_was``) and no event has yet
    # shown a run of this start at work: on record as where it ran once one does
    # (``_note_ran_on``). None otherwise.
    started_on: str | None = None
    # Output permissions of commands still represented in this session’s job registry.
    job_sources: dict[str, tuple[Callable[[], bool], Callable[[], Awaitable[bool]]]] = field(default_factory=dict)
    # Text increments and tool output waiting to be written as one event row.
    taken: int = 0
    text: list[str] = field(default_factory=list)
    text_size: int = 0
    updates: dict[str, list[str]] = field(default_factory=dict)
    update_names: dict[str, str] = field(default_factory=dict)
    # Locally allocated audit references for native todo/goal events of this run.
    control_calls: dict[str, tuple[call_audit.Call, str]] = field(default_factory=dict)
    # Input number -> pending audit and (for a stand-alone steer) its original envelope.
    answer_receipts: dict[int, tuple[call_audit.Call, _Unsaid | None]] = field(default_factory=dict)
    # Set while a host callback waits for the user's answer.
    question: asyncio.Future[dict[str, Any]] | None = None
    # Done the moment the answer to that question is in, before whoever
    # asked goes on. Set and taken away with the question it was asked
    # with (``_ask``): the answer to another one does not do it.
    at_answer: Callable[[], None] | None = None
    # Which question the commission waits with (its ``id`` in what the
    # ledger has of it), asked through a tool call or by a report: an
    # answer that was read against another one is not this one's.
    question_id: str = ""
    ask_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # True after a ``waiting`` report: the answer becomes the session's next work.
    awaiting_prompt: bool = False
    # Whether the run that made that report has ended, and an answer that
    # arrived before it did.
    run_ended: bool = False
    held_answer: str | None = None
    # An answer sent as the session's next work that no event has yet shown
    # it took. Should the session close first, it is taken up again with it.
    untaken_answer: str | None = None
    # Set once the session has been given its first work. Until then, what is
    # passed on to it waits in the notes, which go to it right after that work.
    ready: bool = False
    closing: bool = False
    # A runtime was asked to open its session and took the request: from
    # then on the session is the runtime's to close, also when the start
    # fails after it.
    opened_in_runtime: bool = False
    # What was said in the session had been removed, being old, when this
    # start came to it (``_leave_cleared``).
    cleared_before: bool = False
    # The runtime the session is in and its name (``runtimes.py``), from the
    # moment it is started there.
    runtime: Any = None
    runtime_name: str | None = None
    # dsh, though it was made ready, opened no session for it and the
    # built-in runtime took it: the event in which dsh says why is on its way.
    dsh_refused: bool = False
    # Model requests already counted against the quota before they were
    # sent; that many usage reports are not counted again.
    prepaid_requests: int = 0
    # Set when the session is closed before its work was given: what was
    # passed on for that work is kept when the session is released.
    keep_notes: bool = False
    # How often everything had been stopped when this place was taken
    # (``TaskAgentManager.forget_failed_starts``): a start of it that fails
    # after another stop is not noted as one that failed in its session.
    stops_seen: int = 0
    # What this start is to send that came from the user: what an earlier
    # failed start kept, the sentence it was given, what was passed on
    # while it was set up. Sending is not taking: it stays until an event
    # shows the session at work on it, and is kept for the next start when
    # this one fails before its prompt reached the session's transcript.
    carried: list[str] = field(default_factory=list)
    # Texts sent to the session (prompt and steer). A finished run that had
    # taken fewer is followed by a run that takes the rest; until that one
    # ends, the earlier one's end is held here and decides nothing.
    sent: int = 0
    wind_up_notice_num: int | None = None
    held_end: dict[str, Any] | None = None
    # Every text is sent under a number of its own that is never given
    # again (``serial`` counts them), which the runtime says with a
    # refusal. ``numbered`` has, for those that are neither known to be
    # taken nor refused, which of the texts sent each is: the next may be
    # on its way before a refusal of this one is heard of, so the one
    # refused need not be the last one sent (``_withdraw``).
    serial: int = 0
    numbered: dict[int, int] = field(default_factory=dict)
    # How runs ended that may still be said to have taken a text: which
    # run (where the runtime numbers them), which texts it left open as it
    # ended (``EndedEvent.open_inputs``), and what its senders were told
    # of it (its words, and how the commission stood). For a text that is
    # said to be taken only after its run ended (``_on_taken``): its
    # senders are told the same, and not what a later run made of the
    # commission. Kept for as long as one of those texts is neither taken
    # nor given up (``_ends_kept``), and no longer.
    ends: list[tuple[int | None, frozenset[int], str, str]] = field(default_factory=list)
    # The end of a run (the event) that is being acted on: from where it is
    # taken up until its senders are told. For where whoever handles the
    # events is stopped in between, as the host shuts down
    # (``_owe_what_is_left``).
    ending: dict[str, Any] | None = None
    # The end of a run is being looked at this moment: whether the commission
    # is done with it, rests, or waits on. What waits to be handed to the
    # session is kept back meanwhile (``_hand_to``): steered in now, it would
    # start a run in a session that is about to be closed. Counted: a
    # landing that puts the commission down as done keeps it back the same
    # way (``tree_work.py``), and may do so while the end of the run before
    # is still being looked at.
    settling: int = 0
    # The session is open with no run under way and none to come by itself
    # soon: its commission waits for task agents it started, or for
    # background jobs. What is handed to it then starts a turn.
    idle: bool = False
    # Wake requests whose text was steered into the session and that no
    # event has yet shown it took. Should the session close first, they are
    # put back, to be handed over again.
    handed: dict[int, list[int]] = field(default_factory=dict)
    # Those among them that it took and whose senders were not yet told
    # that the turn is over, by the number of the text that brought them:
    # what the end of a run tells of, as far as that run got, and nothing
    # else (``_turn_over``).
    took: dict[int, list[int]] = field(default_factory=dict)
    # Commissions copies of this session finished that a text steered in
    # tells of, by the number of that text: told once the session took it
    # (``_on_taken``), and told again otherwise (``_tell_of_copies``).
    copies_told: dict[int, list[str]] = field(default_factory=dict)
    # Those of them in a text it was withdrawn (refused, or never sent).
    copies_dropped: list[str] = field(default_factory=list)
    # Likewise the commissions handed back to it that a text tells of, each
    # with the copy that handed it back: told again where it is not taken.
    handed_told: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    handed_dropped: list[tuple[str, str]] = field(default_factory=list)
    # The commission as the ledger last told of it (every change of its
    # status is told), and as it was let rest since: how it stood when a
    # turn ended, for where the ledger cannot be read just then.
    stands: Commission | None = None
    # Until when (the loop's clock) nothing more is handed to the session:
    # it refused a text that brought wake requests, and is not asked again
    # at once.
    refused_until: float = 0.0
    # The address and the name of the model the session was started with.
    model: tuple[Any, Any] | None = None
    # Whether what it sends goes with the built-in free key: only then are
    # its requests counted against the free daily quota (``_charge``).
    free: bool = False
    # Same for ``model.fallback_model`` when single-hop availability fallback is configured.
    fallback_free: bool = False
    # Optional fallback model name used for token-usage attribution when ``fallback=True``.
    fallback_model: str | None = None
    # Set once the task agent was told to hand over what it has, the user
    # having allowed no more to be used: how many model requests it has left
    # for that. None while it works as usual.
    wind_up_left: int | None = None
    # Whether this runtime session has already checked the ledger for a
    # persisted ``wind_up_left`` from an earlier run of the same round.
    wind_up_hydrated: bool = False
    # The run it was told in is over. What the runtime was told goes with
    # the run it was told for, so it is said again before the next request,
    # should the session be given more of the same round.
    wind_up_told_again: bool = True
    # The host ended the commission itself when those were used, and closes
    # the session: what the run says as it is stopped decides nothing.
    wound_up: bool = False
    # The session is a copy of a project's session that a commission of
    # that project is carried on in, the session itself being at another
    # one (``_carry_on_in_copy``): which session it was copied from.
    carries_on_for: str | None = None
    # The tool whose call in such a copy hands the commission back to the
    # session itself, once one was called; the requests the copy has left
    # to write down what it found, once it was told to (None before); and
    # what it wrote since.
    hand_back: str | None = None
    hand_back_left: int | None = None
    findings: list[str] = field(default_factory=list)
    # Set once it is handed back, with what is carried back: the session is
    # closed, and what its runs say as they end decides nothing; the
    # commission goes on in the session itself once the copy is closed.
    handing_back: str | None = None
    # Set once the leader of a project handed the commission over
    # (``_cb_hand_over``): to which session, what that one is called, and
    # the leader's brief. What the leader's runs say as they end decides
    # nothing from then on; the session is closed once its run is over, and
    # the commission goes on in the other one (``_handed_over``).
    # Then its preset, whether it was made for this commission, and whether
    # it changes files.
    handing_over: tuple[str, str, str, str, bool, bool] | None = None
    # Whether the session was opened, for this commission, with a tool that
    # changes files; None until it is opened. What its preset says by now
    # may differ (a template changed since): this is what the run has.
    changes_files: bool | None = None
    # Set once this session emits its first model output, tool start, usage,
    # error, or terminal event (or is discarded). Used by ``start_team`` to
    # briefly stagger sibling members of the same preset so they hit a warm
    # prompt cache instead of cold-writing N identical prefixes in parallel.
    first_output: asyncio.Event = field(default_factory=asyncio.Event)
    # Set when an idle waiting_user runtime is unloaded to free its slot; the
    # ledger stays in waiting_user and cold-resumes when the user answers.
    unloaded_for_wait: bool = False
    # Question id captured while an idle waiting_user unload is in flight, plus
    # any answer received during the handoff before ``closed`` releases the slot.
    unloaded_question_id: str = ""
    unloaded_answer: tuple[str, str | None, dict[str, list[str]] | None, bool] | None = None
    # Number of waking background jobs/monitors last reported by the runtime.
    waking_jobs: int = 0


# How many ends of runs a session keeps at the most (``_Session.ends``):
# a backstop, far above what texts are ever open at once.
_ENDS_KEPT_MAX = 64


def _carried_on(commission: Commission) -> bool:
    """Whether a commission is of the kind that is carried on in a copy of its session while that one is held.

    One that she dispatched (or promised), and nothing else: not a task
    agent another one started, a question another session asked, or what
    another session wrote, which are at home in a session of their own.
    """
    return commission.parent_id is None and commission.source in ("dispatch", "promised")


def _forked_work_text(done: list[Commission], handed: list[tuple[Commission, str]]) -> str:
    """Return what a project's session is told of commissions copies of it finished (``done``) and handed back.

    Each with the user's words (``TASK_AGENT_FORKED_WORK_ASKED_MAX_TOKENS``),
    what came of it, and the copy it was worked on in, all within
    ``TASK_AGENT_FORKED_WORK_MAX_TOKENS``. Composed here, with no model asked.
    """
    from config import nekopower_settings as settings
    from config.prompts import prompts_nekopower_brain as texts
    from utils.tokenize import count_tokens, truncate_to_tokens

    count = len(done) + len(handed)
    if not count:
        return ""
    # Each within an even share of what is left once the words around them
    # are counted: every one that is put on record as told is told, and
    # none is cut off whole by the ones before it. (The line breaks between
    # them counted too, one token each.)
    share = max(
        0,
        settings.TASK_AGENT_FORKED_WORK_MAX_TOKENS
        - count_tokens(texts.TASK_AGENT_FORKED_WORK.format(items=""))
        - (count - 1),
    ) // count

    def words(item: Commission) -> str:
        return " ".join((item.user_text or item.dispatch_text or item.title).split())

    def line(template: str, item: Commission, result: str | None, **fields: str) -> str:
        # What it is, where, and how it ended are said whole; what is cut
        # to the share is the user's words (``TASK_AGENT_FORKED_WORK_ASKED_MAX_TOKENS``
        # at most, a third of what is left) and then what came of it.
        bare = template.format(asked="", **fields, **({"result": ""} if result is not None else {}))
        room = max(0, share - count_tokens(bare))
        asked = truncate_to_tokens(words(item), min(settings.TASK_AGENT_FORKED_WORK_ASKED_MAX_TOKENS, room // 3))
        if result is None:
            return template.format(asked=asked, **fields)
        left = max(0, room - count_tokens(asked))
        return template.format(asked=asked, result=truncate_to_tokens(result, left), **fields)

    lines = [
        # Named by the copy it was worked on in (as ``read_session`` takes it).
        line(
            texts.TASK_AGENT_FORKED_WORK_ITEM,
            item,
            " ".join((item.result_summary or item.status_reason or "").split()),
            outcome=texts.TASK_AGENT_FORKED_WORK_OUTCOMES.get(item.status, item.status),
            session=str(item.session_id or "")[:8],
        )
        for item in done
    ] + [line(texts.TASK_AGENT_FORKED_WORK_HANDED_ITEM, item, None, session=copy_id[:8]) for item, copy_id in handed]
    # (Cut once more to the share, for where a tokenizer counts the joined
    # words otherwise than their pieces: what is cut then is the end.)
    return texts.TASK_AGENT_FORKED_WORK.format(items="\n".join(truncate_to_tokens(text, share) for text in lines))


def _number(value: Any) -> int | None:
    """Return the whole number an event carries; None for anything else (a boolean is not one)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _ends_kept(session: _Session) -> None:
    """Let go of how those runs ended of which no text can be said to have been taken by them any more.

    A run is kept for the texts it named as open when it ended, while one
    of them is still open here (sent, and neither said to be taken nor
    given up): however many runs come and go meanwhile, none of which is
    kept for a text it did not name.
    """
    session.ends = [item for item in session.ends if any(number in session.handed for number in item[1])][
        -_ENDS_KEPT_MAX:
    ]


def _ended_as(session: _Session, event: dict[str, Any], number: int) -> tuple[str, str] | None:
    """Return what the senders were told of the run that took a text which is said to be taken late; None if not kept.

    Which run that was, the runtime says (``run``): the text may have
    gone to an earlier run first, whose answer never got there. One that
    does not say is taken for the first that left this text open.
    """
    run = _number(event.get("run"))
    if run is not None:
        ended = next((item for item in session.ends if item[0] == run), None)
    else:
        ended = next((item for item in session.ends if number in item[1]), None)
    return (ended[2], ended[3]) if ended is not None else None


def _not_refused(session: _Session, upto: int) -> None:
    """Forget the numbers the texts up to one were sent under: taken, they are not refused any more."""
    for key in [key for key, value in session.numbered.items() if value <= upto]:
        del session.numbered[key]


def _withdraw(session: _Session, serial: Any) -> list[int]:
    """Take a text the session did not get out of the count of those sent; returns the wake requests it brought.

    By the number it was sent under (``_Session.numbered``), and with no
    such number the last one sent, which is what a runtime that names
    none means. The texts sent after it move up by one: the runtime
    numbers what it takes, and this one it never took, so what it calls
    the n-th from here on is what was sent as the n+1-th. A number that
    is not known (the text was taken, or withdrawn before) withdraws
    nothing.
    """
    if _number(serial) is not None:
        number = session.numbered.pop(serial, None)
        if number is None:
            return []
    else:
        number = session.sent
        for key in [key for key, value in session.numbered.items() if value == number]:
            del session.numbered[key]
    wakes = session.handed.pop(number, None) or []
    if session.started_as is not None and number == session.started_as_with:
        # The text that tells it of a change of its preset is the one it did not get: it is
        # not taken to know of it by whatever is taken under that number next, and is told
        # with its next start.
        session.started_as = None
    if session.pr_repair_input is not None:
        if session.pr_repair_input == number:
            session.pr_repair_input = None
        elif session.pr_repair_input > number:
            session.pr_repair_input -= 1
    told = session.copies_told.pop(number, None)
    if told:
        session.copies_dropped.extend(told)
    handed = session.handed_told.pop(number, None)
    if handed:
        session.handed_dropped.extend(handed)
    for pending in (session.handed, session.answer_receipts, session.copies_told, session.handed_told):
        for later in sorted(key for key in pending if key > number):
            pending[later - 1] = pending.pop(later)
    for key, value in session.numbered.items():
        if value > number:
            session.numbered[key] = value - 1
    if session.wind_up_notice_num is not None:
        if session.wind_up_notice_num == number:
            # Sentinel: the steered wind-up notice itself was refused/withdrawn
            # and must be re-delivered before consuming wind-up budget.
            session.wind_up_notice_num = -1
        elif session.wind_up_notice_num > number:
            session.wind_up_notice_num -= 1
    session.sent -= 1
    return wakes


def _refused_answer(session: _Session, event: dict[str, Any]):
    if not session.answer_receipts or event.get("command") not in ("prompt", "steer", "follow_up"):
        return None
    serial = _number(event.get("serial"))
    number = session.numbered.get(serial) if serial is not None else session.sent
    return session.answer_receipts.pop(number, None)


def _refusal(session: _Session, event: dict[str, Any]) -> list[int]:
    """Take the text a refusal is about out of the count of those sent; returns the wake requests it brought.

    Refused, the session never took it. What it was to hand over is not
    left under its number, which the next text gets (and whose being
    taken would then count for this one). Which text it was, the runtime
    says (``serial``): the next one may have been sent before this was
    heard of, and is not the one that was refused. A refusal of anything
    but a text, or with none sent, takes nothing out.
    """
    if event.get("command") in ("prompt", "steer", "follow_up", "redirect") and session.sent > 0:
        return _withdraw(session, event.get("serial"))
    return []


class _Handed(str):
    """A text that brings what wake requests were to hand over; ``wakes`` are their ids.

    It goes the way every text for a commission goes (sent at once, kept
    for when the commission is started, carried over a start that failed),
    and where it is sent at last, the session is noted to have these
    requests on their way (``_send_text``).
    """

    wakes: tuple[int, ...]

    def __new__(cls, text: str, wakes: Iterable[int]) -> "_Handed":
        made = super().__new__(cls, text)
        made.wakes = tuple(wakes)
        return made


class _Unsaid(str):
    """A text nobody said: what a model wrote, which the host hands on (the answer of a copy of another session).

    It goes the way every text for a commission goes, as a ``_Handed``
    does, and wherever it is sent at last it is sent as no word of the
    user's (``_send_text``): it carries nobody's permissions, and the run
    it starts is not one the user spoke in.
    """

    def __new__(cls, text: str, recipient: str) -> "_Unsaid":
        answer = super().__new__(cls, text)
        answer.recipient = recipient
        answer.retried = False
        answer.from_dialogue = False
        return answer


class _Found(str):
    """What a copy of a project's session wrote down for a commission it hands back (``_handed_back``).

    A model wrote it, in that commission's own work: it is sent as no word
    of the user's and is not read for what the user wants of the devices.
    It is no answer from another session (``_Unsaid``): it goes the way any
    text of the commission goes.
    """


class _NonHumanNote(str):
    """A text sent to a session that did not come from a human user (child result, peer message, or system notice).

    Preserves ``human=False`` provenance across queues, ``_resume``,
    ``_said_while_handed``, and carried-over starts so automated inputs are
    never misattributed as human speech after cold restarts.
    """


def preset_change_note(was: str, now: str, template: Any, *, in_dsh: bool) -> str:
    """Return what a session is told of a change of its preset, with the first message of the start after it.

    In the built-in runtime its system prompt and its tools are the new
    preset's by then, and it is told so. In dsh the system prompt is the
    process's, and what a session is told of its role came with its
    first message: it is told the new role here, and, where its preset
    is without tools that write files or run commands, that it does not
    use the ones dsh still offers it (the host cannot keep those from a
    session there, and it stays in the runtime it was begun in).
    """
    from config.prompts import prompts_nekopower_presets as presets
    from nekopower.host.templates import model_name

    names = {"was": model_name(was), "now": model_name(now)}
    if not in_dsh:
        return presets.PRESET_CHANGED.format(**names)
    said = presets.PRESET_CHANGED_IN_DSH.format(role=template.body or presets.PRESET_CHANGED_NO_ROLE, **names)
    kept_off = preset_keeps_off_in_dsh(now, template)
    return f"{said} {kept_off}" if kept_off else said


def preset_notes(was: str, now: str, template: Any, *, in_dsh: bool, above: bool, opens: bool) -> list[str]:
    """Return what the first message of a start says of the session's preset, before anything else; empty for nothing.

    A change of it (``was``: what its task agent last knew itself as,
    empty when that is what it has), where what was said under the
    other preset is ``above`` in the conversation that takes the
    message: a session that holds none of it begins as what it is.
    And in dsh, with every commission that is opened there (``opens``),
    that the tools dsh has of its own which the preset is without are
    not used: nothing but being told holds a session to that there, a
    template may have come to withhold them since the session's first
    message, and dsh sums its conversations up by itself. (Said once
    where the change is told, which says it as well.)
    """
    if was and above:
        return [preset_change_note(was, now, template, in_dsh=in_dsh)]
    if in_dsh and opens:
        kept_off = preset_keeps_off_in_dsh(now, template)
        return [kept_off] if kept_off else []
    return []


def preset_keeps_off_in_dsh(preset: str, template: Any) -> str:
    """Return what a session in dsh is told of the tools dsh has of its own that its preset is without; empty for none.

    Tools that write or edit files and tools that run commands: the
    host cannot keep them from a session in dsh, so a session of a
    preset that is without them is told not to use them, after what it
    is told of its role (which says it has none).
    """
    from config.prompts import prompts_nekopower_presets as presets
    from nekopower.host.templates import model_name

    withheld = template.withheld()
    kept_off = [
        words
        for tools, words in (
            (("write", "edit"), presets.PRESET_IN_DSH_FILES),
            (("bash", "pwsh"), presets.PRESET_IN_DSH_COMMANDS),
        )
        if set(tools) <= withheld
    ]
    if not kept_off:
        return ""
    return presets.PRESET_IN_DSH_KEEPS_OFF.format(what=" or ".join(kept_off), now=model_name(preset))


def _shows_work_taken(event: dict[str, Any], sent: int) -> bool:
    """Whether a session event shows the session took everything sent to it.

    A refusal does not, nor does the session closing. The end of a run that
    took fewer texts than were sent is an earlier run's end.
    """
    kind = event.get("type")
    if kind == "error":
        return False
    if kind == "ended":
        if event.get("reason") == "closed":
            return False
        inputs = event.get("inputs")
        return not isinstance(inputs, int) or inputs >= sent
    return True


def _may_be_a_record(path: str) -> bool:
    """Return whether a path among the files a commission works on is to be looked at as another session's record.

    One that has a second name (a hard link), or that is named like a
    file a session keeps of itself, by the name it is asked under or by
    what that leads to (a link under another name). Blocking: it asks the
    file system, and reads no file.
    """
    import os
    from pathlib import Path

    from nekopower.runtime.snapshot import SYSTEM_FILE

    kept = (*TRANSCRIPT_NAMES, SYSTEM_FILE, DSH_SESSION_NAME)
    if Path(path).name in kept or _has_second_name(path):
        return True
    try:
        return Path(os.path.realpath(path)).name in kept
    except OSError:
        return False


def _has_second_name(path: str) -> bool:
    """Whether a path is a file that has more than one name (a hard link). Blocking."""
    import os
    import stat

    try:
        found = os.stat(path)
    except OSError:
        return False  # Not there: nothing to tell from it.
    return stat.S_ISREG(found.st_mode) and found.st_nlink > 1


def _lies_in(
    directory: Any, files: set[tuple[int, int]], apart: dict[str, set[tuple[int, int]]], limit: int
) -> bool:
    """Whether one of some files lies in a directory under any of its names, however deep. Blocking.

    The files are told by device and number, which is what a second name
    (a hard link) shares with the first. Read as a search of the
    directory reads it: through no link and no junction, and not into a
    directory a version control system keeps of itself (a file of such a
    name is a file like any other: a working tree of git has one). The
    directories in ``apart`` are not gone into: other sessions' own
    directories, which are ruled on by themselves. They are given by
    name, each name with which directories of that name they are, by
    device and number: a directory is told by what it is, however the
    path to it is written, and is asked of itself only where its name
    is one of theirs. (Names are compared as ``os.path.normcase``
    leaves them, which is not everywhere as the file system compares
    them: where it takes two ways of writing a name for one and the
    directory is met under the other, it is not known for one of theirs
    and is gone into. That refuses a search which need not be refused,
    and allows none. What the listing says of a directory's number is
    not gone by: at a mount point it is another, and on Windows it
    costs the call all the same.)
    What kind of entry it is, the directory tells; the entry itself is
    asked only where more must be known (which file it is), as that
    costs a call each. No more than ``limit`` entries are looked at: a
    directory that has more is taken to hold one of the files, as it
    cannot be told that it does not. So is one whose reading breaks off
    part of the way; one that cannot be opened at all is passed over, as
    a search passes over it. A directory is read an entry at a time, and
    no further than the limit: one with a great many entries is not read
    whole to find that it has too many.
    """
    import os

    # (The search's own test of what a link is, junctions included.)
    from nekopower.runtime.tools.search import VCS_DIRECTORIES, _entry_is_link

    looked = 0
    pending = [os.fspath(directory)]
    while pending:
        try:
            listing = os.scandir(pending.pop())
        except OSError:
            continue  # Not to be read: nor is it by a search.
        with listing:
            try:
                for entry in listing:
                    looked += 1
                    if looked > limit:
                        return True
                    try:
                        if _entry_is_link(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name in VCS_DIRECTORIES:
                                continue
                            named = apart.get(os.path.normcase(entry.name))
                            if named:
                                # Named like one that is set apart: asked
                                # of itself which directory it is.
                                found = os.stat(entry.path, follow_symlinks=False)
                                if (found.st_dev, found.st_ino) in named:
                                    continue
                            pending.append(entry.path)
                            continue
                        # Whether it has a second name, and which file it
                        # is, only the file itself tells on every system.
                        found = os.stat(entry.path, follow_symlinks=False)
                    except OSError:
                        continue
                    if found.st_nlink > 1 and (found.st_dev, found.st_ino) in files:
                        return True
            except OSError:
                # Broken off part of the way (a share that went away, say):
                # it cannot be told what the rest of it holds.
                return True
    return False


def _shows_run_at_work(event: dict[str, Any]) -> bool:
    """Whether a session event shows a run at work on what it was given.

    ``started`` does not: it answers the start, before any work is sent.
    Nor does an error or an end other than a completed run.
    """
    kind = event.get("type")
    if kind == "ended":
        return event.get("reason") == "completed"
    return kind in ("text", "tool_start", "tool_update", "tool_end", "report", "usage", "host_request")


def _in_builtin(session_dir: Any) -> bool:
    """Whether the built-in runtime keeps a plain or archived transcript in a session directory. Blocking."""
    for name in TRANSCRIPT_NAMES:
        try:
            if (session_dir / name).stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def _in_dsh(session_dir: Any) -> bool:
    """Whether dsh holds a session for a session directory. Blocking.

    dsh keeps what was said itself; the driver leaves a note of which of
    its sessions is this one's (``nekopower.dsh.driver.SESSION_FILE``).
    """
    try:
        return (session_dir / DSH_SESSION_NAME).is_file()
    except OSError:
        return False


def _has_transcript(session_dir: Any) -> bool:
    """Whether something was ever said in a session directory, in either runtime. Blocking."""
    return _in_builtin(session_dir) or _in_dsh(session_dir)


def _begun_in(session: Any, session_dir: Any) -> str | None:
    """Return the runtime that holds what was said in a session, if one does. Blocking.

    The ledger tells which runtime had the session last (``session`` is a
    ``ledger.Session``); the session directory tells whether anything came
    of it. A runtime that was given the session and never opened it holds
    nothing of it, and neither does one whose record was removed since,
    being old: such a session is free to be opened in the other.
    """
    if session.runtime == RUNTIME_DSH:
        return RUNTIME_DSH if _in_dsh(session_dir) else None
    if session.runtime == RUNTIME_BUILTIN:
        return RUNTIME_BUILTIN if _in_builtin(session_dir) else None
    return None


def _has_files(session_dir: Any) -> bool:
    """Whether a session directory holds anything but a transcript: a working directory, say. Blocking."""
    try:
        return any(item.name not in TRANSCRIPT_NAMES for item in session_dir.iterdir())
    except OSError:
        return False


def default_runtime_factory(on_event: Callable[[dict[str, Any]], None], host: Any) -> Any:
    """Return the built-in runtime in a child process."""
    from nekopower.runtime import SubprocessRuntime

    return SubprocessRuntime(on_event, host=host)


def answer_words(answer: dict[str, Any]) -> str:
    """Return what the user answered a question with, as one line for the record: what was picked, then the words."""
    picked = answer.get("selected")
    labels = [
        label
        for group in (picked.values() if isinstance(picked, dict) else ())
        if isinstance(group, list)
        for label in group
        if isinstance(label, str) and label
    ]
    said = str(answer.get("text") or "").strip()
    return "; ".join([*labels, *([said] if said else [])])


def _label_in_reply(label: str, lowered_reply: str) -> bool:
    """Match an option ``label`` against ``lowered_reply`` with ASCII word boundaries.

    Prevents short ASCII tokens such as ``"no"`` or ``"1"`` from false-matching
    inside longer words or numbers (e.g. ``"node"`` or ``"10"``), while keeping
    natural substring matching for CJK labels that do not use whitespace boundaries.
    """
    needle = label.strip().lower()
    if not needle:
        return False
    left_ascii = needle[0].isascii() and (needle[0].isalnum() or needle[0] == "_")
    right_ascii = needle[-1].isascii() and (needle[-1].isalnum() or needle[-1] == "_")
    if not left_ascii and not right_ascii:
        return needle in lowered_reply
    prefix = r"(?<![a-z0-9_])" if left_ascii else ""
    suffix = r"(?![a-z0-9_])" if right_ascii else ""
    return re.search(f"{prefix}{re.escape(needle)}{suffix}", lowered_reply) is not None


def build_answers(questions: list[Any], text: str, selected: Any = None) -> dict[str, Any]:
    """Turn the user's reply into the answer shape ``ask_user_question`` expects.

    Every question gets the reply as its free-text answer; an option whose
    label occurs in the reply is selected as well.

    ``selected`` is what the user picked with a button, where the answer
    came from a page that shows the options: for each question, by where it
    stands among the questions ("0", "1", ...; the ids are the model's own
    and need not differ), the labels picked. Each question then gets the
    ones named for it that are options of that question, in the order the
    question has them, and none is looked for in the reply: the words are
    what the user added, and may hold the label of an option that was not
    picked.
    """
    lowered = text.lower()
    picked = selected if isinstance(selected, dict) else None
    answers = []
    for index, question in enumerate(questions):
        if not isinstance(question, dict):
            continue
        option_entries: list[tuple[str, str | None]] = []
        for option in question.get("options") or []:
            if isinstance(option, dict):
                label = option.get("label")
                raw_value = option.get("value")
                value = raw_value.strip() if isinstance(raw_value, str) and raw_value.strip() else None
            else:
                label = option
                value = None
                # A bare number where a label belongs (not what the tool asks for, and a model may
                # write it all the same): the pages show it as its digits, and hand those back.
                if isinstance(label, (int, float)) and not isinstance(label, bool):
                    label = str(int(label)) if float(label).is_integer() else str(label)
            if isinstance(label, str) and label:
                option_entries.append((label, value))
        if picked is not None:
            mine = picked.get(str(index))
            # The pages show a label without the blanks around it, and hand it back so (or hand
            # back a structured option's stable ``value``): compared without blanks, and given
            # to the task agent as the question has it.
            submitted = [str(each).strip() for each in mine] if isinstance(mine, list) else []
            value_to_index: dict[str, int] = {}
            label_to_index: dict[str, int] = {}
            for opt_idx, (label, value) in enumerate(option_entries):
                if value is not None and value not in value_to_index:
                    value_to_index[value] = opt_idx
                stripped_label = label.strip()
                if stripped_label not in label_to_index:
                    label_to_index[stripped_label] = opt_idx
            matched_indices: set[int] = set()
            for token in submitted:
                if not token:
                    continue
                if token in value_to_index:
                    matched_indices.add(value_to_index[token])
                elif token in label_to_index:
                    matched_indices.add(label_to_index[token])
            chosen = [
                label
                for opt_idx, (label, _value) in enumerate(option_entries)
                if opt_idx in matched_indices
            ]
        else:
            chosen = [label for label, _value in option_entries if _label_in_reply(label, lowered)]
        if not question.get("multi_select"):
            chosen = chosen[:1]
        answers.append({"id": str(question.get("id", index)), "selected": chosen, "custom": text})
    return {"answers": answers}


_PERMISSION_CLAUSE_SEP_RE = re.compile(r"[，,、;；。！？!?\n]+|\.(?=\s|$)")
# Edge punctuation stripped when normalizing approval/denial clauses. Excludes
# quotes, brackets, and ASCII hyphen ``-`` so filenames like ``'check the weather'``,
# JSON objects, and negative numbers like ``-1`` are never partially stripped.
_PERMISSION_EDGE_PUNCT = " \t\r\n.,;:!?，。；：！？、~～…·—–"
# Punctuation that connects an answer to an adjacent ``also_new`` clause at the
# splice boundary only. Deliberately excludes meaningful data punctuation such
# as ``-``, quotes, braces, brackets, parentheses, colons, dots, or slashes so
# values like ``-1``, ``{"x": 1, "y": 2}``, or ``/tmp/a`` stay verbatim.
_ALSO_NEW_CONNECTING_PUNCT = " \t\r\n,;，、；。！？!?"


_APOSTROPHE_TRANSLATION = str.maketrans({"’": "'", "‘": "'"})


def _normalize_line_endings(text: str) -> str:
    """Convert CRLF/CR line endings to LF while preserving all other whitespace verbatim."""
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def _normalize_for_match_with_map(raw: str) -> tuple[str, list[int], list[int]]:
    """Collapse horizontal whitespace and blank lines for matching while preserving quotes verbatim.

    Curly quotes (``“”``, ``‘’``) stay intact so ``_enclosure_depths`` pairs them
    accurately across ASCII and CJK text without misreading an opening curly single
    quote after a CJK character as an English apostrophe.

    Returns ``(normalized, raw_starts, raw_ends)`` where every index ``i`` in
    ``normalized`` corresponds to ``raw[raw_starts[i]:raw_ends[i]]`` without
    mutating ``raw`` itself.
    """
    out_chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    idx = 0
    length = len(raw)

    while idx < length and raw[idx].isspace():
        idx += 1

    while idx < length:
        ch = raw[idx]
        if ch.isspace():
            ws_start = idx
            saw_newline = False
            while idx < length and raw[idx].isspace():
                if raw[idx] == "\n":
                    saw_newline = True
                idx += 1
            if idx >= length:
                break
            out_chars.append("\n" if saw_newline else " ")
            starts.append(ws_start)
            ends.append(idx)
            continue
        out_chars.append(ch)
        starts.append(idx)
        ends.append(idx + 1)
        idx += 1

    return "".join(out_chars), starts, ends


def _slice_raw_from_norm(
    raw: str,
    starts: list[int],
    ends: list[int],
    n_start: int,
    n_end: int,
) -> str:
    """Map a normalized slice ``[n_start, n_end)`` back to the exact verbatim slice of ``raw``.

    Preserves leading horizontal indentation on the first line of a multiline block
    so indented snippets (e.g. YAML or code after a newline) keep relative indentation.
    """
    if n_start >= n_end or n_start < 0 or n_end > len(starts):
        return ""
    r_start = starts[n_start]
    r_end = ends[n_end - 1]
    if "\n" in raw[r_start:r_end]:
        line_start = raw.rfind("\n", 0, r_start) + 1
        if raw[line_start:r_start] and all(ch in " \t" for ch in raw[line_start:r_start]):
            r_start = line_start
    return raw[r_start:r_end]


def _normalize_preserving_newlines(text: str) -> str:
    """Collapse horizontal whitespace while preserving line breaks as clause boundaries."""
    norm, _starts, _ends = _normalize_for_match_with_map(_normalize_line_endings(text))
    return norm


def _leading_separator_dash_len(text: str, *, preceded_by_space: bool = True) -> int:
    """Return length of a standalone leading dash separator (em/en dash or ``--``+), else 0.

    An em/en dash run counts as a separator only when whitespace (or string end)
    appears on at least one side, never word-internal dashes such as
    ``report—final.csv`` or ``reminders—no``. An ASCII ``--`` run counts as a
    separator only when followed by end-of-string or whitespace, never CLI flags
    such as ``--dry-run`` or ``--verbose``.
    """
    if not text:
        return 0
    if text[0] in "—–":
        dash_end = 1
        while dash_end < len(text) and text[dash_end] in "—–":
            dash_end += 1
        if preceded_by_space or dash_end == len(text) or text[dash_end].isspace():
            return dash_end
        return 0
    if text.startswith("--"):
        dash_end = 2
        while dash_end < len(text) and text[dash_end] == "-":
            dash_end += 1
        if dash_end == len(text) or text[dash_end].isspace():
            return dash_end
    return 0


def _trailing_separator_dash_len(text: str, *, followed_by_space: bool = False) -> int:
    """Return length of a standalone trailing dash separator (em/en dash or ``--``+), else 0.

    An em/en dash run counts as a separator only when whitespace (or string start)
    appears on at least one side, never word-attached dashes such as ``report—``.
    An ASCII ``--`` run counts as a separator only when preceded by start-of-string
    or whitespace, never word-attached suffixes such as ``report--``.
    """
    if not text:
        return 0
    if text[-1] in "—–":
        dash_start = len(text) - 1
        while dash_start > 0 and text[dash_start - 1] in "—–":
            dash_start -= 1
        if followed_by_space or dash_start == 0 or text[dash_start - 1].isspace():
            return len(text) - dash_start
        return 0
    if text.endswith("--"):
        dash_start = len(text) - 2
        while dash_start > 0 and text[dash_start - 1] == "-":
            dash_start -= 1
        if dash_start == 0 or text[dash_start - 1].isspace():
            return len(text) - dash_start
    return 0


def _trim_splice_left(text: str) -> str:
    """Strip only connecting punctuation and standalone separator dashes at the left edge after a removed span."""
    pos = 0
    length = len(text)
    stripped_dash = False
    while pos < length:
        while pos < length and text[pos] in _ALSO_NEW_CONNECTING_PUNCT:
            pos += 1
        if pos >= length:
            break
        if text[pos] == "." and (pos + 1 == length or text[pos + 1].isspace()):
            pos += 1
            continue
        preceded_by_space = not stripped_dash and pos > 0 and text[pos - 1].isspace()
        dash_len = _leading_separator_dash_len(text[pos:], preceded_by_space=preceded_by_space)
        if dash_len > 0:
            pos += dash_len
            stripped_dash = True
            continue
        break
    return text[pos:]


def _trim_splice_right(text: str) -> str:
    """Strip only connecting punctuation and standalone separator dashes at the right edge before a removed span."""
    end = len(text)
    stripped_dash = False
    while end > 0:
        while end > 0 and text[end - 1] in _ALSO_NEW_CONNECTING_PUNCT:
            end -= 1
        if end <= 0:
            break
        followed_by_space = not stripped_dash and end < len(text) and text[end].isspace()
        dash_len = _trailing_separator_dash_len(text[:end], followed_by_space=followed_by_space)
        if dash_len > 0:
            end -= dash_len
            stripped_dash = True
            continue
        break
    return text[:end]


def _is_cjk_text(text: str) -> bool:
    """Return whether ``text`` contains any CJK or Japanese kana character."""
    if text.isascii():
        return False
    return any(
        "\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff"
        for ch in text
    )


def _casefold_with_map(text: str) -> tuple[str, Sequence[int], Sequence[int]]:
    """Casefold ``text`` (normalizing curly apostrophes for matching) and map indices back to ``text``.

    Characters whose casefold expands (such as ``ß`` -> ``ss`` or ``İ`` -> ``i\\u0307``)
    shift string offsets between ``text`` and ``text.casefold()``; mapping every
    folded offset back to ``text`` indices prevents slicing bugs. Curly single
    quotes/apostrophes (``’`` / ``‘``) are normalized to ``'`` only here (never
    before ``_enclosure_depths``) so phrase matching recognizes contractions like
    ``don’t`` while keeping paired ``‘…’`` quotes enclosed.
    """
    folded = text.translate(_APOSTROPHE_TRANSLATION).casefold()
    if len(folded) == len(text):
        length = len(text)
        return folded, range(length), range(1, length + 1)
    folded_parts: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for raw_idx, ch in enumerate(text):
        piece = ch.translate(_APOSTROPHE_TRANSLATION).casefold()
        folded_parts.append(piece)
        for _ in piece:
            starts.append(raw_idx)
            ends.append(raw_idx + 1)
    return "".join(folded_parts), starts, ends


def _folded_span_to_raw(
    f_start: int, f_end: int, starts: Sequence[int], ends: Sequence[int]
) -> tuple[int, int] | None:
    """Convert a folded-string slice ``[f_start, f_end)`` to original indices, or ``None`` if mid-char."""
    if f_start < 0 or f_end > len(starts) or f_start >= f_end:
        return None
    if f_start > 0 and starts[f_start] == starts[f_start - 1]:
        return None
    if f_end < len(starts) and starts[f_end] == starts[f_end - 1]:
        return None
    return starts[f_start], ends[f_end - 1]


def _is_word_char(ch: str) -> bool:
    """Return whether ``ch`` is an identifier/word character (equivalent to regex ``\\w``)."""
    return ch.isalnum() or ch == "_"


def _find_word_bounded_spans(
    text: str,
    needle_lower: str,
    *,
    folded_text: str | None = None,
    starts: Sequence[int] | None = None,
    ends: Sequence[int] | None = None,
) -> list[tuple[int, int]]:
    """Find all raw ``(start, end)`` spans of ``needle_lower`` using pure ``str.find``.

    Respects word boundaries at non-CJK edges and maps casefold-expanded
    offsets back to ``text`` without building dynamic regular expressions.
    """
    if not needle_lower:
        return []
    if folded_text is None or starts is None or ends is None:
        folded_text, starts, ends = _casefold_with_map(text)
    check_left = _is_word_char(needle_lower[0]) and not _is_cjk_text(needle_lower[0])
    check_right = _is_word_char(needle_lower[-1]) and not _is_cjk_text(needle_lower[-1])
    spans: list[tuple[int, int]] = []
    pos = 0
    f_len = len(folded_text)
    n_len = len(needle_lower)
    while True:
        idx = folded_text.find(needle_lower, pos)
        if idx < 0:
            break
        end = idx + n_len
        left_ok = not check_left or idx == 0 or not _is_word_char(folded_text[idx - 1])
        right_ok = not check_right or end == f_len or not _is_word_char(folded_text[end])
        if left_ok and right_ok:
            raw_span = _folded_span_to_raw(idx, end, starts, ends)
            if raw_span is not None:
                spans.append(raw_span)
        pos = idx + 1
    return spans


def _is_apostrophe_letter(ch: str) -> bool:
    """Return whether ``ch`` is a Latin or Cyrillic letter that can flank an inline apostrophe."""
    if not ch.isalpha():
        return False
    if ch.isascii():
        return True
    return unicodedata.name(ch, "").startswith(("LATIN ", "CYRILLIC "))


_SYM_QUOTE_CHARS = frozenset({
    '"', "'", "＂", "＇", "｀",
    "′", "″", "‴", "‵", "‶", "‷",
    "ʺ", "ʹ", "ˮ", "〃", "❠",
})
_APOSTROPHE_SYM_QUOTES = frozenset({"'"})
_ESCAPE_SYM_QUOTES = frozenset({'"', "'"})
_MEASUREMENT_PRIME_QUOTES = frozenset({"′", "″"})

_BRACKET_OPEN_TO_CLOSER: dict[str, str] = {
    "(": ")",
    "[": "]",
    "{": "}",
    "（": "）",
    "［": "］",
    "｛": "｝",
    "＜": "＞",
    "【": "】",
    "〔": "〕",
    "〖": "〗",
    "〘": "〙",
    "〚": "〛",
    "〈": "〉",
    "《": "》",
    "⟨": "⟩",
    "｟": "｠",
    "❮": "❯",
    "❰": "❱",
    "❲": "❳",
    "❴": "❵",
    "⟦": "⟧",
    "⟪": "⟫",
    "⟬": "⟭",
    "⟮": "⟯",
    "⦃": "⦄",
    "⦅": "⦆",
    "⦇": "⦈",
    "⦉": "⦊",
    "⦋": "⦌",
    "⦍": "⦎",
    "⦏": "⦐",
    "⦑": "⦒",
    "⦓": "⦔",
    "⦕": "⦖",
    "⦗": "⦘",
    "⧘": "⧙",
    "⧚": "⧛",
    "⧼": "⧽",
    "⸨": "⸩",
    "⸢": "⸣",
    "⸤": "⸥",
}
_KNOWN_BRACKET_CLOSERS = frozenset(_BRACKET_OPEN_TO_CLOSER.values())

_QUOTE_OPEN_TO_CLOSERS: dict[str, frozenset[str]] = {
    "“": frozenset({"”"}),
    "‘": frozenset({"’"}),
    "„": frozenset({"”", "“"}),
    "‚": frozenset({"’", "‘"}),
    "‟": frozenset({"”", "‟"}),
    "‛": frozenset({"’", "‛"}),
    "〝": frozenset({"〞", "〟"}),
    "「": frozenset({"」"}),
    "『": frozenset({"』"}),
    "｢": frozenset({"｣"}),
    "﹁": frozenset({"﹂"}),
    "﹃": frozenset({"﹄"}),
    "«": frozenset({"»"}),
    "‹": frozenset({"›"}),
    "❝": frozenset({"❞"}),
    "❛": frozenset({"❜"}),
    "❟": frozenset({"❠", "❟"}),
    "🙶": frozenset({"🙷"}),
    "🙸": frozenset({"🙷", "🙶"}),
}

_REVERSED_PF_OPEN_TO_CLOSER: dict[str, str] = {
    "»": "«",
    "›": "‹",
    "”": "”",
    "’": "’",
}

_BLOCKQUOTE_LEAD_CHARS = frozenset({">", "＞", "»", "›", "❯", "│", "┃", "▎", "▍", "▌"})
_BLOCKQUOTE_LINE_LEAD_CHARS = frozenset({">", "＞", "❯", "│", "┃", "▎", "▍", "▌"})


class _RawLineInfo(NamedTuple):
    """CommonMark block-level classification for one LF-delimited line of raw text."""

    start: int
    end: int
    kind: str  # "blank" | "fenced" | "blockquote" | "indented_code" | "normal"
    indent_cols: int
    fence_action: str = ""  # "open" | "close" | ""
    fence_mark_end: int = 0  # absolute char offset of opening mark start or closing mark end
    container_indent_cols: int = 0  # active enclosing list container content column (0 at root)
    is_block_boundary: bool = False  # True for leaf ATX headings and thematic breaks
    starts_new_block: bool = False  # True when the line starts a list item (breaks prior block only)


def _leading_indent_cols(line: str) -> tuple[int, int]:
    """Return ``(indent_columns, first_non_indent_idx)`` using CommonMark 4-column tab stops."""
    cols = 0
    pos = 0
    length = len(line)
    while pos < length:
        ch = line[pos]
        if ch == " ":
            cols += 1
            pos += 1
        elif ch == "\t":
            cols += 4 - (cols % 4)
            pos += 1
        else:
            break
    return cols, pos


def _parse_block_fence_open(line: str) -> tuple[str, int, int] | None:
    """Return ``(fence_char, fence_len, mark_pos)`` if ``line`` opens a CommonMark fenced code block."""
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line):
        return None
    fence_ch = line[pos]
    if fence_ch not in ("`", "~"):
        return None
    end_pos = pos + 1
    while end_pos < len(line) and line[end_pos] == fence_ch:
        end_pos += 1
    fence_len = end_pos - pos
    if fence_len < 3:
        return None
    # CommonMark 4.5: backtick code fence info strings cannot contain backticks.
    if fence_ch == "`" and "`" in line[end_pos:]:
        return None
    return fence_ch, fence_len, pos


def _match_block_fence_close(line: str, fence_ch: str, fence_len: int) -> int | None:
    """Return relative end index after closing fence chars if ``line`` closes the open block fence."""
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line) or line[pos] != fence_ch:
        return None
    end_pos = pos + 1
    while end_pos < len(line) and line[end_pos] == fence_ch:
        end_pos += 1
    if end_pos - pos < fence_len:
        return None
    if not all(ch in " \t\r" for ch in line[end_pos:]):
        return None
    return end_pos


_HTML_STRIKE_OPEN_RE = re.compile(r"<(del|s|strike)(?:\s[^<>]*)?>", re.IGNORECASE)
_HTML_STRIKE_CLOSE_RE = re.compile(r"</(del|s|strike)\s*>", re.IGNORECASE)


def _strip_indent_cols(line: str, cols_to_strip: int) -> tuple[str, int, int]:
    """Strip ``cols_to_strip`` leading columns using 4-column tab stops.

    Returns ``(remainder, char_offset, synthetic_spaces)`` where ``remainder``
    starts with ``synthetic_spaces`` spaces if a tab straddles or sits at an
    unaligned column on the container boundary.
    """
    cols = 0
    pos = 0
    length = len(line)
    while pos < length and cols < cols_to_strip:
        ch = line[pos]
        if ch == " ":
            cols += 1
            pos += 1
        elif ch == "\t":
            next_cols = cols + (4 - (cols % 4))
            if next_cols > cols_to_strip:
                synth = next_cols - cols_to_strip
                return (" " * synth) + line[pos + 1 :], pos + 1, synth
            cols = next_cols
            pos += 1
        else:
            break
    if pos < length and line[pos] == "\t" and (cols % 4) != 0:
        next_cols = cols + (4 - (cols % 4))
        synth = next_cols - cols_to_strip
        return (" " * synth) + line[pos + 1 :], pos + 1, synth
    return line[pos:], pos, 0


def _parse_list_item_content_start(line: str) -> tuple[int, int, bool] | None:
    """Return ``(content_col, content_pos, can_interrupt_paragraph)`` if ``line`` opens a CommonMark list item."""
    if _is_thematic_break(line):
        return None
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line):
        return None
    length = len(line)
    ch = line[pos]
    if ch in ("-", "*", "+"):
        marker_end = pos + 1
        can_interrupt = True
    elif ch.isascii() and ch.isdigit():
        d_end = pos + 1
        while d_end < length and line[d_end].isascii() and line[d_end].isdigit() and (d_end - pos) < 9:
            d_end += 1
        if d_end >= length or line[d_end] not in (".", ")"):
            return None
        marker_end = d_end + 1
        can_interrupt = int(line[pos:d_end]) == 1
    else:
        return None

    marker_col_end = indent_cols + (marker_end - pos)
    if marker_end >= length:
        return marker_col_end + 1, length, False
    if line[marker_end] not in (" ", "\t"):
        return None
    col = marker_col_end
    scan = marker_end
    while scan < length and line[scan] in (" ", "\t"):
        if line[scan] == " ":
            col += 1
        else:
            col += 4 - (col % 4)
        scan += 1
    ws_cols = col - marker_col_end
    if scan >= length:
        return marker_col_end + 1, length, False
    if ws_cols > 4:
        return None
    return col, scan, can_interrupt


def _is_atx_heading(line: str) -> bool:
    """Return whether ``line`` is a CommonMark ATX heading (1-6 ``#`` followed by space/tab/EOL)."""
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line) or line[pos] != "#":
        return False
    end_pos = pos + 1
    while end_pos < len(line) and line[end_pos] == "#":
        end_pos += 1
    if end_pos - pos > 6:
        return False
    return end_pos == len(line) or line[end_pos] in (" ", "\t", "\r")


def _is_thematic_break(line: str) -> bool:
    """Return whether ``line`` is a CommonMark thematic break (``---`` / ``***`` / ``___``)."""
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line):
        return False
    marker = line[pos]
    if marker not in ("-", "*", "_"):
        return False
    count = 0
    for ch in line[pos:]:
        if ch == marker:
            count += 1
        elif ch not in (" ", "\t", "\r"):
            return False
    return count >= 3


def _is_setext_heading_underline(line: str) -> bool:
    """Return whether ``line`` is a CommonMark setext heading underline (0-3 spaces + ``=``+ or ``-``+)."""
    indent_cols, pos = _leading_indent_cols(line)
    if indent_cols > 3 or pos >= len(line):
        return False
    marker = line[pos]
    if marker not in ("=", "-"):
        return False
    stripped = line[pos:].rstrip(" \t\r")
    return bool(stripped) and all(ch == marker for ch in stripped)


def _strip_blockquote_prefixes(line: str) -> str | None:
    """Strip one or more leading blockquote markers (and optional single space/tab) from ``line``."""
    current = line
    stripped_any = False
    while True:
        indent_cols, pos = _leading_indent_cols(current)
        if indent_cols > 3 or pos >= len(current) or current[pos] not in _BLOCKQUOTE_LINE_LEAD_CHARS:
            break
        stripped_any = True
        after = pos + 1
        if after < len(current) and current[after] == " ":
            after += 1
        elif after < len(current) and current[after] == "\t":
            # CommonMark 5.1: a tab after '>' expands to 3 spaces, consuming 1 as the optional space.
            current = "  " + current[after + 1 :]
            continue
        current = current[after:]
    return current if stripped_any else None


def _is_backslash_escaped(text: str, idx: int, line_start: int) -> bool:
    """Return whether ``text[idx]`` is preceded by an odd run of backslashes on the same line."""
    bs = 0
    pos = idx - 1
    while pos >= line_start and text[pos] == "\\":
        bs += 1
        pos -= 1
    return (bs % 2) == 1


def _scan_raw_markdown_lines(raw: str) -> list[_RawLineInfo]:
    """Classify each LF-delimited line of ``raw`` using CommonMark block rules before whitespace folding."""
    lines: list[_RawLineInfo] = []
    if not raw:
        return lines
    # (fence_ch, fence_len, container_min_indent)
    in_fence: tuple[str, int, int] | None = None
    list_indents: list[int] = []
    in_paragraph = False
    bq_in_paragraph = False
    bq_in_fence: tuple[str, int] | None = None

    line_start = 0
    length = len(raw)
    while line_start <= length:
        nl_idx = raw.find("\n", line_start)
        line_end = length if nl_idx < 0 else nl_idx
        line = raw[line_start:line_end]
        indent_cols, _pos = _leading_indent_cols(line)
        is_blank = not line.strip()
        fence_action = ""
        fence_mark_end = line_end
        is_block_boundary = False
        starts_new_block = False

        if in_fence is not None:
            fence_ch, fence_len, min_indent = in_fence
            if min_indent > 0 and not is_blank and indent_cols < min_indent:
                # Leaving the list container implicitly closes its unclosed fenced block.
                in_fence = None
                in_paragraph = False
                while list_indents and indent_cols < list_indents[-1]:
                    list_indents.pop()
                back = len(lines) - 1
                while (
                    back >= 0
                    and lines[back].kind == "fenced"
                    and not raw[lines[back].start : lines[back].end].strip()
                ):
                    b_info = lines[back]
                    lines[back] = _RawLineInfo(
                        start=b_info.start,
                        end=b_info.end,
                        kind="blank",
                        indent_cols=b_info.indent_cols,
                    )
                    back -= 1
            else:
                kind = "fenced"
                in_paragraph = False
                if not is_blank:
                    if min_indent > 0:
                        inner_line, char_off, synth = _strip_indent_cols(line, min_indent)
                    else:
                        inner_line, char_off, synth = line, 0, 0
                    close_end = _match_block_fence_close(inner_line, fence_ch, fence_len)
                    if close_end is not None:
                        in_fence = None
                        fence_action = "close"
                        fence_mark_end = line_start + char_off + max(0, close_end - synth)
                lines.append(
                    _RawLineInfo(
                        start=line_start,
                        end=line_end,
                        kind=kind,
                        indent_cols=indent_cols,
                        fence_action=fence_action,
                        fence_mark_end=fence_mark_end,
                    )
                )
                if nl_idx < 0:
                    break
                line_start = nl_idx + 1
                continue

        if is_blank:
            kind = "blank"
            line_container_indent = list_indents[-1] if list_indents else 0
            in_paragraph = False
            bq_in_paragraph = False
            bq_in_fence = None
        else:
            popped_list = False
            while list_indents and indent_cols < list_indents[-1]:
                list_indents.pop()
                popped_list = True

            line_container_indent = list_indents[-1] if list_indents else 0
            list_fence: tuple[str, int, int, int] | None = None
            fence_open: tuple[str, int, int] | None = None

            if list_indents:
                inner_line, char_off, synth = _strip_indent_cols(line, list_indents[-1])
            else:
                inner_line, char_off, synth = line, 0, 0
                fence_open = _parse_block_fence_open(line)

            if fence_open is None:
                while inner_line:
                    if list_indents:
                        inner_fence = _parse_block_fence_open(inner_line)
                        if inner_fence is not None:
                            list_fence = (
                                inner_fence[0],
                                inner_fence[1],
                                list_indents[-1],
                                char_off + max(0, inner_fence[2] - synth),
                            )
                            break
                    list_start = _parse_list_item_content_start(inner_line)
                    if list_start is None:
                        break
                    sub_col, sub_pos, can_interrupt = list_start
                    if in_paragraph and not popped_list and not starts_new_block and not can_interrupt:
                        break
                    starts_new_block = True
                    base_col = list_indents[-1] if list_indents else 0
                    list_indents.append(base_col + sub_col)
                    char_off += max(0, sub_pos - synth)
                    synth = max(0, synth - sub_pos)
                    inner_line = inner_line[sub_pos:]

            if fence_open is not None:
                kind = "fenced"
                in_fence = (fence_open[0], fence_open[1], 0)
                list_indents.clear()
                in_paragraph = False
                bq_in_paragraph = False
                bq_in_fence = None
                fence_action = "open"
                fence_mark_end = line_start + fence_open[2]
            elif list_fence is not None:
                kind = "fenced"
                in_fence = (list_fence[0], list_fence[1], list_fence[2])
                in_paragraph = False
                bq_in_paragraph = False
                bq_in_fence = None
                fence_action = "open"
                fence_mark_end = line_start + list_fence[3]
            else:
                bq_inner = _strip_blockquote_prefixes(inner_line if list_indents else line)
                if bq_inner is not None:
                    kind = "blockquote"
                    in_paragraph = False
                    if bq_in_fence is not None:
                        bq_in_paragraph = False
                        if _match_block_fence_close(bq_inner, bq_in_fence[0], bq_in_fence[1]) is not None:
                            bq_in_fence = None
                    elif not bq_inner.strip():
                        bq_in_paragraph = False
                    else:
                        inner_open = _parse_block_fence_open(bq_inner)
                        if inner_open is not None:
                            bq_in_fence = (inner_open[0], inner_open[1])
                            bq_in_paragraph = False
                        elif (
                            _is_atx_heading(bq_inner)
                            or _is_thematic_break(bq_inner)
                            or (bq_in_paragraph and _is_setext_heading_underline(bq_inner))
                        ):
                            bq_in_paragraph = False
                        elif not bq_in_paragraph and _leading_indent_cols(bq_inner)[0] >= 4:
                            bq_in_paragraph = False
                        else:
                            bq_in_paragraph = True
                elif bq_in_paragraph and not _is_atx_heading(line) and not _is_thematic_break(line):
                    # CommonMark lazy continuation line inside an open blockquote paragraph.
                    kind = "blockquote"
                    in_paragraph = False
                else:
                    bq_in_paragraph = False
                    bq_in_fence = None
                    code_base = list_indents[-1] if list_indents else 0
                    if indent_cols >= code_base + 4 and not in_paragraph:
                        kind = "indented_code"
                        in_paragraph = False
                    else:
                        kind = "normal"
                        leaf_line = inner_line if list_indents else line
                        if (
                            _is_atx_heading(leaf_line)
                            or _is_thematic_break(leaf_line)
                            or (
                                in_paragraph
                                and not popped_list
                                and not starts_new_block
                                and _is_setext_heading_underline(leaf_line)
                            )
                        ):
                            is_block_boundary = True
                            in_paragraph = False
                        else:
                            in_paragraph = bool(leaf_line.strip())

        lines.append(
            _RawLineInfo(
                start=line_start,
                end=line_end,
                kind=kind,
                indent_cols=indent_cols,
                fence_action=fence_action,
                fence_mark_end=fence_mark_end,
                container_indent_cols=line_container_indent,
                is_block_boundary=is_block_boundary,
                starts_new_block=starts_new_block,
            )
        )
        if nl_idx < 0:
            break
        line_start = nl_idx + 1
    return lines


def _find_raw_line_index(lines: list[_RawLineInfo], raw_offset: int) -> int:
    """Return index of the line in ``lines`` containing ``raw_offset``."""
    lo = 0
    hi = len(lines) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if lines[mid].start <= raw_offset:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _is_blocked_raw_markdown_span(lines: list[_RawLineInfo], raw_start: int, raw_end: int) -> bool:
    """Return whether raw slice ``[raw_start, raw_end)`` sits in a fenced, blockquote, or indented-code block."""
    if not lines or raw_start >= raw_end:
        return False
    first_idx = _find_raw_line_index(lines, raw_start)
    last_idx = _find_raw_line_index(lines, raw_end - 1)
    first_line = lines[first_idx]
    if first_line.kind in ("fenced", "blockquote", "indented_code"):
        return True
    if (first_line.indent_cols - first_line.container_indent_cols) >= 4:
        return True
    return any(lines[line_idx].kind == "blockquote" for line_idx in range(first_idx, last_idx + 1))


def _map_raw_depths_to_norm(raw_depths: list[int], starts: list[int], ends: list[int]) -> list[int]:
    """Project raw-text enclosure depths onto normalized character indices."""
    if not starts:
        return [raw_depths[-1] if raw_depths else 0]
    mapped: list[int] = []
    for r_start, r_end in zip(starts, ends):
        if r_end - r_start <= 1:
            mapped.append(raw_depths[r_start])
        else:
            mapped.append(min(raw_depths[pos] for pos in range(r_start, r_end)))
    mapped.append(raw_depths[ends[-1]])
    return mapped


def _is_quotation_mark_symbol(ch: str) -> bool:
    """Return whether ``ch`` is an ornamental or Unicode character named as a quotation mark."""
    return "QUOTATION MARK" in unicodedata.name(ch, "")


def _is_ascii_apostrophe_left(ch: str) -> bool:
    """Return whether ``ch`` can precede a Latin/Cyrillic apostrophe (letter or ASCII digit)."""
    return _is_apostrophe_letter(ch) or (ch.isascii() and ch.isdigit())


def _is_measurement_prime(text: str, idx: int) -> bool:
    """Return whether ``text[idx]`` is a prime/double-prime measurement unit after an ASCII digit."""
    return (
        text[idx] in _MEASUREMENT_PRIME_QUOTES
        and idx > 0
        and text[idx - 1].isascii()
        and text[idx - 1].isdigit()
    )


def _is_inline_curly_apostrophe(text: str, idx: int) -> bool:
    """Return whether ``text[idx]`` is a curly right apostrophe inside a contraction or possessive."""
    return (
        text[idx] == "’"
        and idx > 0
        and idx + 1 < len(text)
        and _is_ascii_apostrophe_left(text[idx - 1])
        and _is_apostrophe_letter(text[idx + 1])
    )


def _is_inline_ascii_apostrophe(text: str, idx: int) -> bool:
    """Return whether ``text[idx]`` is an inline ASCII apostrophe inside a contraction or possessive."""
    return (
        text[idx] == "'"
        and idx > 0
        and idx + 1 < len(text)
        and _is_ascii_apostrophe_left(text[idx - 1])
        and _is_apostrophe_letter(text[idx + 1])
    )


def _scan_enclosure_and_strike(
    text: str,
    *,
    _lines: list[_RawLineInfo] | None = None,
    quotes_only: bool = False,
) -> tuple[list[int], list[bool]]:
    """Return ``(depths, strike_mask)`` over ``text``.

    ``depths`` has length ``len(text) + 1`` (nesting depth before each index) and
    ``strike_mask`` has length ``len(text)`` marking every character belonging to
    matched GFM strikethrough (flanking ``~...~`` and ``~~...~~``, excluding
    ``~~~``+ fences, non-flanking tildes, and code spans/blocks) or HTML deletion
    tags (``<del>``, ``<s>``, ``<strike>``).
    """
    length = len(text)
    depths = [0] * (length + 1)
    strike_mask = [False] * length
    if length == 0:
        return depths, strike_mask

    lines = _lines if _lines is not None else _scan_raw_markdown_lines(text)
    normal_mask = [False] * length
    inline_eligible_mask = [False] * length
    line_start_by_pos = [0] * length
    for line_idx, info in enumerate(lines):
        for pos in range(info.start, info.end):
            line_start_by_pos[pos] = info.start
        if info.end < length:
            line_start_by_pos[info.end] = info.start
        if info.kind == "normal":
            for pos in range(info.start, info.end):
                normal_mask[pos] = True
                inline_eligible_mask[pos] = True
            if info.end < length:
                inline_eligible_mask[info.end] = True
                if (
                    not info.is_block_boundary
                    and line_idx + 1 < len(lines)
                    and lines[line_idx + 1].kind == "normal"
                    and not lines[line_idx + 1].is_block_boundary
                    and not lines[line_idx + 1].starts_new_block
                ):
                    normal_mask[info.end] = True
        elif info.kind == "blank":
            for pos in range(info.start, info.end):
                inline_eligible_mask[pos] = True
            if info.end < length:
                inline_eligible_mask[info.end] = True

    def run_length(ch: str, start_idx: int) -> int:
        end_idx = start_idx + 1
        while end_idx < length and text[end_idx] == ch:
            end_idx += 1
        return end_idx - start_idx

    def _is_gfm_whitespace(ch: str) -> bool:
        return not ch or ch.isspace()

    def _is_gfm_punctuation(ch: str) -> bool:
        return bool(ch) and unicodedata.category(ch).startswith(("P", "S"))

    def is_left_flanking_tilde(start_idx: int, rl: int) -> bool:
        end_idx = start_idx + rl
        after_ch = text[end_idx] if end_idx < length and normal_mask[end_idx] else ""
        if _is_gfm_whitespace(after_ch):
            return False
        if not _is_gfm_punctuation(after_ch):
            return True
        before_ch = text[start_idx - 1] if start_idx > 0 and normal_mask[start_idx - 1] else ""
        return _is_gfm_whitespace(before_ch) or _is_gfm_punctuation(before_ch)

    def is_right_flanking_tilde(start_idx: int, rl: int) -> bool:
        before_ch = text[start_idx - 1] if start_idx > 0 and normal_mask[start_idx - 1] else ""
        if _is_gfm_whitespace(before_ch):
            return False
        if not _is_gfm_punctuation(before_ch):
            return True
        end_idx = start_idx + rl
        after_ch = text[end_idx] if end_idx < length and normal_mask[end_idx] else ""
        return _is_gfm_whitespace(after_ch) or _is_gfm_punctuation(after_ch)

    block_id_by_pos = [-1] * length
    block_ranges: list[tuple[int, int]] = []
    cur_bid = -1
    cur_bstart = -1
    for pos in range(length):
        if normal_mask[pos]:
            if cur_bid < 0:
                cur_bid = len(block_ranges)
                cur_bstart = pos
            block_id_by_pos[pos] = cur_bid
        elif cur_bid >= 0:
            block_ranges.append((cur_bstart, pos))
            cur_bid = -1
    if cur_bid >= 0:
        block_ranges.append((cur_bstart, length))

    backtick_runs_by_block: dict[tuple[int, int], list[int]] = {}
    for bid, (b_start, b_end) in enumerate(block_ranges):
        scan = b_start
        while scan < b_end:
            if text[scan] == "`":
                rl = run_length("`", scan)
                backtick_runs_by_block.setdefault((bid, rl), []).append(scan)
                scan += rl
                continue
            scan += 1

    def find_exact_closing_backticks(backtick_len: int, start_idx: int) -> int | None:
        bid = block_id_by_pos[start_idx] if start_idx < length else -1
        if bid < 0:
            return None
        runs = backtick_runs_by_block.get((bid, backtick_len))
        if not runs:
            return None
        run_idx = bisect_left(runs, start_idx)
        if run_idx < len(runs):
            return runs[run_idx] + backtick_len
        return None

    def has_exact_closing_backticks(backtick_len: int, start_idx: int) -> bool:
        return find_exact_closing_backticks(backtick_len, start_idx) is not None

    right_tildes_by_block: dict[tuple[int, int], list[int]] = {}
    unescaped_bt_pos_by_block: dict[int, list[int]] = {}
    unescaped_bt_len_by_block: dict[int, list[int]] = {}
    for bid, (b_start, b_end) in enumerate(block_ranges):
        scan = b_start
        bt_pos: list[int] = []
        bt_len: list[int] = []
        while scan < b_end:
            ch_s = text[scan]
            if ch_s == "`":
                if _is_backslash_escaped(text, scan, line_start_by_pos[scan]):
                    scan += 1
                    continue
                rl = run_length("`", scan)
                bt_pos.append(scan)
                bt_len.append(rl)
                scan += rl
                continue
            if ch_s == "~":
                if _is_backslash_escaped(text, scan, line_start_by_pos[scan]):
                    scan += 1
                    continue
                rl = run_length("~", scan)
                if rl in (1, 2) and is_right_flanking_tilde(scan, rl):
                    right_tildes_by_block.setdefault((bid, rl), []).append(scan)
                scan += rl
                continue
            scan += 1
        if bt_pos:
            unescaped_bt_pos_by_block[bid] = bt_pos
            unescaped_bt_len_by_block[bid] = bt_len

    tilde_closing_memo: dict[tuple[int, int, int], bool] = {}

    def has_exact_closing_tilde(expected_len: int, start_idx: int) -> bool:
        bid = block_id_by_pos[start_idx] if start_idx < length else -1
        if bid < 0:
            return False
        rt_list = right_tildes_by_block.get((bid, expected_len))
        if not rt_list:
            return False
        bt_pos = unescaped_bt_pos_by_block.get(bid)
        bt_len = unescaped_bt_len_by_block.get(bid)
        cur = start_idx
        visited: list[int] = []
        result = False
        while True:
            rt_idx = bisect_left(rt_list, cur)
            if rt_idx >= len(rt_list):
                result = False
                break
            next_rt = rt_list[rt_idx]
            if not bt_pos:
                result = True
                break
            bt_idx = bisect_left(bt_pos, cur)
            if bt_idx >= len(bt_pos) or next_rt < bt_pos[bt_idx]:
                result = True
                break
            bt_start = bt_pos[bt_idx]
            memo_key = (bid, expected_len, bt_start)
            cached = tilde_closing_memo.get(memo_key)
            if cached is not None:
                result = cached
                break
            visited.append(bt_start)
            rl = bt_len[bt_idx]
            close_end = find_exact_closing_backticks(rl, bt_start + rl)
            cur = close_end if close_end is not None else bt_start + rl
        for bt_start in visited:
            tilde_closing_memo[(bid, expected_len, bt_start)] = result
        return result

    def has_closing_html_strike(tag_lower: str, start_idx: int) -> bool:
        scan = start_idx
        nested = 0
        while scan < length:
            if not inline_eligible_mask[scan]:
                scan += 1
                continue
            ch_s = text[scan]
            if ch_s == "`" and normal_mask[scan] and not _is_backslash_escaped(text, scan, line_start_by_pos[scan]):
                rl = run_length("`", scan)
                close_end = find_exact_closing_backticks(rl, scan + rl)
                scan = close_end if close_end is not None else scan + rl
                continue
            if ch_s == "<":
                close_m = _HTML_STRIKE_CLOSE_RE.match(text, scan)
                if close_m is not None and close_m.group(1).lower() == tag_lower:
                    if nested == 0:
                        return True
                    nested -= 1
                    scan = close_m.end()
                    continue
                open_m = _HTML_STRIKE_OPEN_RE.match(text, scan)
                if open_m is not None and open_m.group(1).lower() == tag_lower:
                    nested += 1
                    scan = open_m.end()
                    continue
            scan += 1
        return False

    def has_closing_sym(quote: str, start_idx: int) -> bool:
        scan = start_idx + 1
        while scan < length:
            if not inline_eligible_mask[scan]:
                scan += 1
                continue
            if quote in _ESCAPE_SYM_QUOTES and text[scan] == "\\" and scan + 1 < length and text[scan + 1] != "\n":
                scan += 2
                continue
            if text[scan] == quote:
                if quote in _APOSTROPHE_SYM_QUOTES and _is_inline_ascii_apostrophe(text, scan):
                    scan += 1
                    continue
                if _is_measurement_prime(text, scan):
                    scan += 1
                    continue
                return True
            scan += 1
        return False

    def has_closing_char(target: str, start_idx: int) -> bool:
        scan = start_idx + 1
        while scan < length:
            if not inline_eligible_mask[scan]:
                scan += 1
                continue
            if text[scan] == target:
                if target == "’" and _is_inline_curly_apostrophe(text, scan):
                    scan += 1
                    continue
                return True
            scan += 1
        return False

    def has_qmark_ahead(start_idx: int) -> bool:
        return any(
            inline_eligible_mask[scan] and _is_quotation_mark_symbol(text[scan])
            for scan in range(start_idx + 1, length)
        )

    # Stack entries are (kind, expected, is_quote, is_strike).
    stack: list[tuple[str, Any, bool, bool]] = []
    quote_depth = 0
    strike_depth = 0
    in_open_fence = False

    def current_depth() -> int:
        return quote_depth if quotes_only else len(stack)

    def push_frame(kind: str, expected: Any, *, is_quote: bool, is_strike: bool = False) -> None:
        nonlocal quote_depth, strike_depth
        stack.append((kind, expected, is_quote, is_strike))
        if is_quote:
            quote_depth += 1
        if is_strike:
            strike_depth += 1

    def pop_frame() -> None:
        nonlocal quote_depth, strike_depth
        _k, _v, was_quote, was_strike = stack.pop()
        if was_quote:
            quote_depth -= 1
        if was_strike:
            strike_depth -= 1

    for line_idx, info in enumerate(lines):
        if info.kind == "fenced":
            base = current_depth()
            if info.fence_action == "open":
                for pos in range(info.start, info.fence_mark_end + 1):
                    depths[pos] = base
                in_open_fence = True
                for pos in range(info.fence_mark_end + 1, info.end):
                    depths[pos] = base + 1
            elif info.fence_action == "close":
                for pos in range(info.start, info.fence_mark_end):
                    depths[pos] = base + 1
                in_open_fence = False
                for pos in range(info.fence_mark_end, info.end):
                    depths[pos] = base
            else:
                for pos in range(info.start, info.end):
                    depths[pos] = base + 1
            if strike_depth > 0:
                for pos in range(info.start, info.end):
                    strike_mask[pos] = True
            if info.end < length:
                next_is_fenced = line_idx + 1 < len(lines) and lines[line_idx + 1].kind == "fenced"
                if not next_is_fenced:
                    in_open_fence = False
                depths[info.end] = base + (1 if in_open_fence else 0)
                if strike_depth > 0:
                    strike_mask[info.end] = True
            continue

        in_open_fence = False

        if info.kind in ("blockquote", "indented_code"):
            base = current_depth()
            for pos in range(info.start, info.end):
                depths[pos] = base + 1
                if strike_depth > 0:
                    strike_mask[pos] = True
            if info.end < length:
                continues_same = line_idx + 1 < len(lines) and lines[line_idx + 1].kind == info.kind
                depths[info.end] = base + (1 if continues_same else 0)
                if strike_depth > 0:
                    strike_mask[info.end] = True
            continue

        if info.kind == "blank":
            base = current_depth()
            for pos in range(info.start, info.end):
                depths[pos] = base
                if strike_depth > 0:
                    strike_mask[pos] = True
            if info.end < length:
                depths[info.end] = base
                if strike_depth > 0:
                    strike_mask[info.end] = True
            continue

        idx = info.start
        line_end = info.end
        while idx < line_end:
            depths[idx] = current_depth()
            if strike_depth > 0:
                strike_mask[idx] = True
            ch = text[idx]

            if stack and stack[-1][0] == "inline_code":
                expected_len = stack[-1][1]
                if ch == "`":
                    rl = run_length("`", idx)
                    cur = current_depth()
                    for offset in range(rl):
                        depths[idx + offset] = cur
                        if strike_depth > 0:
                            strike_mask[idx + offset] = True
                    if rl == expected_len:
                        pop_frame()
                    idx += rl
                    continue
                idx += 1
                continue

            if stack and stack[-1][0] == "sym":
                q = stack[-1][1]
                if q in _ESCAPE_SYM_QUOTES and ch == "\\" and idx + 1 < line_end:
                    depths[idx + 1] = current_depth()
                    if strike_depth > 0:
                        strike_mask[idx + 1] = True
                    idx += 2
                    continue
                if (
                    ch == q
                    and not (q in _APOSTROPHE_SYM_QUOTES and _is_inline_ascii_apostrophe(text, idx))
                    and not _is_measurement_prime(text, idx)
                ):
                    pop_frame()
                idx += 1
                continue

            if _is_inline_curly_apostrophe(text, idx):
                idx += 1
                continue

            if stack:
                top_kind, top_val, top_is_quote, _top_is_strike = stack[-1]
                if top_kind == "strike_tilde" and ch == "~":
                    if _is_backslash_escaped(text, idx, info.start):
                        idx += 1
                        continue
                    rl = run_length("~", idx)
                    cur = current_depth()
                    for offset in range(rl):
                        depths[idx + offset] = cur
                        strike_mask[idx + offset] = True
                    if rl == top_val and is_right_flanking_tilde(idx, rl):
                        pop_frame()
                    idx += rl
                    continue
                if top_kind == "html_strike" and ch == "<":
                    close_m = _HTML_STRIKE_CLOSE_RE.match(text, idx)
                    if close_m is not None and close_m.group(1).lower() == top_val:
                        close_len = close_m.end() - idx
                        cur = current_depth()
                        for offset in range(close_len):
                            depths[idx + offset] = cur
                            strike_mask[idx + offset] = True
                        pop_frame()
                        idx += close_len
                        continue
                if quote_depth == 0 or top_is_quote:
                    if top_kind == "set" and ch in top_val:
                        pop_frame()
                        idx += 1
                        continue
                    if top_kind == "cat_pe" and unicodedata.category(ch) == "Pe" and ch not in _KNOWN_BRACKET_CLOSERS:
                        pop_frame()
                        idx += 1
                        continue
                    if top_kind == "cat_pf" and unicodedata.category(ch) == "Pf":
                        pop_frame()
                        idx += 1
                        continue
                    if top_kind == "qmark" and _is_quotation_mark_symbol(ch):
                        pop_frame()
                        idx += 1
                        continue

            if ch == "`":
                if _is_backslash_escaped(text, idx, info.start):
                    # CommonMark backslash-escaped backtick outside code spans is literal text.
                    idx += 1
                    continue
                rl = run_length("`", idx)
                if has_exact_closing_backticks(rl, idx + rl):
                    depths[idx] = current_depth()
                    push_frame("inline_code", rl, is_quote=True)
                    inner_depth = current_depth()
                    for offset in range(1, rl):
                        depths[idx + offset] = inner_depth
                        if strike_depth > 0:
                            strike_mask[idx + offset] = True
                else:
                    cur = current_depth()
                    for offset in range(rl):
                        depths[idx + offset] = cur
                        if strike_depth > 0:
                            strike_mask[idx + offset] = True
                idx += rl
                continue

            if ch == "~" and quote_depth == 0 and strike_depth == 0:
                if _is_backslash_escaped(text, idx, info.start):
                    idx += 1
                    continue
                rl = run_length("~", idx)
                if rl in (1, 2) and is_left_flanking_tilde(idx, rl) and has_exact_closing_tilde(rl, idx + rl):
                    depths[idx] = current_depth()
                    push_frame("strike_tilde", rl, is_quote=True, is_strike=True)
                    inner_depth = current_depth()
                    strike_mask[idx] = True
                    for offset in range(1, rl):
                        depths[idx + offset] = inner_depth
                        strike_mask[idx + offset] = True
                else:
                    cur = current_depth()
                    for offset in range(rl):
                        depths[idx + offset] = cur
                idx += rl
                continue

            if ch == "<":
                open_m = _HTML_STRIKE_OPEN_RE.match(text, idx)
                if open_m is not None:
                    tag_lower = open_m.group(1).lower()
                    tag_len = open_m.end() - idx
                    can_open_html = (quote_depth == 0 and strike_depth == 0) or (
                        bool(stack) and stack[-1][0] == "html_strike" and stack[-1][1] == tag_lower
                    )
                    if can_open_html and has_closing_html_strike(tag_lower, open_m.end()):
                        depths[idx] = current_depth()
                        push_frame("html_strike", tag_lower, is_quote=True, is_strike=True)
                        inner_depth = current_depth()
                        strike_mask[idx] = True
                        for offset in range(1, tag_len):
                            depths[idx + offset] = inner_depth
                            strike_mask[idx + offset] = True
                        idx += tag_len
                        continue

            if strike_depth > 0:
                # Inside an active strikethrough span, quotes and brackets do not nest on
                # top of the strike frame so unmatched quotes never swallow ``~~`` or ``</del>``.
                idx += 1
                continue

            if ch in _SYM_QUOTE_CHARS:
                if ch in _APOSTROPHE_SYM_QUOTES and idx > 0 and _is_ascii_apostrophe_left(text[idx - 1]):
                    # Contraction or possessive apostrophe, not an opening quote.
                    idx += 1
                    continue
                if _is_measurement_prime(text, idx):
                    # Digit-preceded prime/double-prime measurement unit (e.g. 5′, 5″), not an opening quote.
                    idx += 1
                    continue
                if has_closing_sym(ch, idx):
                    push_frame("sym", ch, is_quote=True)
                idx += 1
                continue

            if ch in _QUOTE_OPEN_TO_CLOSERS:
                push_frame("set", _QUOTE_OPEN_TO_CLOSERS[ch], is_quote=True)
                idx += 1
                continue

            if ch in _REVERSED_PF_OPEN_TO_CLOSER:
                if ch == "’" and idx > 0 and _is_ascii_apostrophe_left(text[idx - 1]):
                    # Possessive/contraction apostrophe (e.g. "New York’s", "90’s"), not an opening quote.
                    idx += 1
                    continue
                closer = _REVERSED_PF_OPEN_TO_CLOSER[ch]
                if has_closing_char(closer, idx):
                    push_frame("set", frozenset({closer}), is_quote=True)
                idx += 1
                continue

            if quote_depth == 0:
                if ch in _BRACKET_OPEN_TO_CLOSER:
                    if ch == "＜" and not has_closing_char("＞", idx):
                        # Unmatched fullwidth less-than sign in a math comparison (e.g. "a ＜ b").
                        idx += 1
                        continue
                    push_frame("set", frozenset({_BRACKET_OPEN_TO_CLOSER[ch]}), is_quote=False)
                    idx += 1
                    continue

            cat = unicodedata.category(ch)
            if quote_depth == 0 and cat == "Ps":
                adj = chr(ord(ch) + 1)
                if unicodedata.category(adj) == "Pe":
                    push_frame("set", frozenset({adj}), is_quote=False)
                else:
                    push_frame("cat_pe", None, is_quote=False)
                idx += 1
                continue
            if cat == "Pi":
                push_frame("cat_pf", None, is_quote=True)
                idx += 1
                continue
            if _is_quotation_mark_symbol(ch):
                name = unicodedata.name(ch, "")
                is_open_qmark = any(
                    tag in name for tag in ("TURNED", "LOW", "REVERSED", "OPENING", "LEFT", "INITIAL")
                )
                if is_open_qmark or has_qmark_ahead(idx):
                    push_frame("qmark", ch, is_quote=True)
                idx += 1
                continue
            idx += 1

        if line_end < length:
            depths[line_end] = current_depth()
            if strike_depth > 0:
                strike_mask[line_end] = True

    depths[length] = current_depth() + (1 if in_open_fence else 0)
    return depths, strike_mask


def _enclosure_depths(
    text: str,
    *,
    _lines: list[_RawLineInfo] | None = None,
    quotes_only: bool = False,
) -> list[int]:
    """Return enclosure nesting depth before each character index (len ``len(text) + 1``).

    Applies CommonMark block-level parsing first (top-level and list-contained
    code fences ```` ``` ```` / ``~~~`` with standalone closing lines, blockquote
    paragraphs with lazy continuation, and indented code blocks) and then tracks
    inline backtick code spans (exact-length matching per CommonMark 6.1, skipping
    backslash-escaped opening backticks outside code spans), GFM strikethrough
    (``~~...~~``) and HTML deletion tags (``<del>``, ``<s>``, ``<strike>``), plus
    ASCII, fullwidth, CJK, ornamental, and general Unicode paired brackets and
    quotes (``Ps``/``Pe``, ``Pi``/``Pf``, and named ``QUOTATION MARK`` symbols)
    while ignoring inline apostrophes (``don't``, ``90’s``), digit-preceded prime
    units (``5′``, ``5″``), and literal brackets inside paired quotes. When
    ``quotes_only`` is ``True``, only quote, code-span, strikethrough, and
    Markdown block depths are reported so parenthetical caveats remain visible
    for conditional/modal checks.
    """
    depths, _strike_mask = _scan_enclosure_and_strike(text, _lines=_lines, quotes_only=quotes_only)
    return depths


def _starts_with_blockquote_marker(text: str) -> bool:
    """Return whether ``text`` begins with a Markdown or typographic blockquote prefix."""
    stripped = text.lstrip(" \t")
    return bool(stripped) and stripped[0] in _BLOCKQUOTE_LEAD_CHARS


def _is_blockquote_span(text: str, start: int, end: int) -> bool:
    """Return whether ``text[start:end]`` starts with or sits on a Markdown blockquote line."""
    span = text[start:end]
    if _starts_with_blockquote_marker(span):
        return True
    line_start = text.rfind("\n", 0, start) + 1
    line_head = text[line_start:end].lstrip(" \t")
    if line_head and line_head[0] in _BLOCKQUOTE_LINE_LEAD_CHARS:
        return True
    for raw_line in span.splitlines():
        stripped_line = raw_line.lstrip(" \t")
        if stripped_line and stripped_line[0] in _BLOCKQUOTE_LINE_LEAD_CHARS:
            return True
    return False


@functools.lru_cache(maxsize=1)
def _permission_bridge_prefixes() -> tuple[str, ...]:
    """Return casefolded ``also_new`` bridge prefixes sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_BRIDGE_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_BRIDGE_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


@functools.lru_cache(maxsize=1)
def _permission_embedded_bridges() -> tuple[str, ...]:
    """Return casefolded unambiguous embedded bridge phrases sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_EMBEDDED_BRIDGE_PHRASES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_EMBEDDED_BRIDGE_PHRASES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


@functools.lru_cache(maxsize=1)
def _permission_embedded_bridges_set() -> frozenset[str]:
    """Return casefolded unambiguous embedded bridge phrases as a frozenset."""
    return frozenset(_permission_embedded_bridges())


@functools.lru_cache(maxsize=1)
def _permission_additive_bridges() -> frozenset[str]:
    """Return casefolded explicit additive bridge phrases."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_ADDITIVE_BRIDGE_PHRASES

    return frozenset(
        phrase.casefold() for values in PERMISSION_ADDITIVE_BRIDGE_PHRASES.values() for phrase in values
    )


def _top_level_clause_spans(text: str, *, depths: list[int] | None = None) -> list[tuple[int, int]]:
    """Return ``(start, end)`` spans of top-level clauses, skipping delimiters inside quotes or brackets."""
    clause_depths = depths if depths is not None else _enclosure_depths(text)
    spans: list[tuple[int, int]] = []
    seg_start = 0
    idx = 0
    length = len(text)

    def push_segment(end_idx: int) -> None:
        s = seg_start
        e = end_idx
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append((s, e))

    while idx < length:
        if clause_depths[idx] == 0:
            match = _PERMISSION_CLAUSE_SEP_RE.match(text, idx)
            if match is not None:
                push_segment(idx)
                idx = match.end()
                seg_start = idx
                continue
            if text[idx] in "—–":
                dash_len = _leading_separator_dash_len(
                    text[idx:], preceded_by_space=(idx > 0 and text[idx - 1].isspace())
                )
            elif text.startswith("--", idx) and (idx == 0 or text[idx - 1].isspace()):
                dash_len = _leading_separator_dash_len(text[idx:], preceded_by_space=True)
            else:
                dash_len = 0
            if dash_len > 0:
                push_segment(idx)
                idx += dash_len
                seg_start = idx
                continue
        idx += 1
    push_segment(length)
    return spans


def _ends_with_clause_sep(text: str) -> bool:
    """Return whether ``text`` ends with a clause separator, line break, or standalone dash."""
    trimmed = text.rstrip(" \t")
    if not trimmed:
        return False
    followed_by_space = len(trimmed) < len(text)
    if _trailing_separator_dash_len(trimmed, followed_by_space=followed_by_space) > 0:
        return True
    if trimmed[-1] == ",":
        return followed_by_space
    return trimmed[-1] in ";.!?，、；。！？\n"


def _same_clause_tail(text: str) -> str:
    """Return the portion of ``text`` after its last top-level clause separator."""
    spans = _top_level_clause_spans(text)
    if not spans:
        return ""
    if _ends_with_clause_sep(text):
        return ""
    start, end = spans[-1]
    return text[start:end].strip()


def _strip_bridge_prefix_detailed(text: str) -> tuple[str, bool, bool]:
    """Strip leading transition/conjunction phrases introducing an ``also_new`` clause.

    Returns ``(cleaned, stripped_any, stripped_additive)``.
    """
    cleaned = text.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return "", False, False
    prefixes = _permission_bridge_prefixes()
    additive = _permission_additive_bridges()
    stripped_any = False
    stripped_additive = False
    while cleaned:
        matched = False
        lowered, starts, ends = _casefold_with_map(cleaned)
        for prefix in prefixes:
            if not lowered.startswith(prefix):
                continue
            raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
            if raw_span is None:
                continue
            rest = cleaned[raw_span[1] :]
            if not rest:
                return "", True, stripped_additive or (prefix in additive)
            if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
                cleaned = rest.lstrip(_PERMISSION_EDGE_PUNCT)
                stripped_any = True
                if prefix in additive:
                    stripped_additive = True
                matched = True
                break
        if not matched:
            break
    return cleaned, stripped_any, stripped_additive


def _strip_bridge_prefix(text: str) -> tuple[str, bool]:
    """Strip leading transition/conjunction phrases introducing an ``also_new`` clause."""
    cleaned, stripped_any, _stripped_additive = _strip_bridge_prefix_detailed(text)
    return cleaned, stripped_any


def _strip_trailing_bridge_detailed(
    text: str, *, edge_punct: str = _ALSO_NEW_CONNECTING_PUNCT
) -> tuple[str, str, bool, bool, bool]:
    """Strip trailing transition phrases preceding an ``also_new`` span with boundary metadata.

    Returns ``(cleaned, raw_before_last_strip, stripped_any, stripped_additive, stripped_embedded)``.
    """
    cleaned = text.rstrip(edge_punct)
    if not cleaned:
        return "", text.rstrip(" \t"), False, False, False
    bridges = _permission_bridge_prefixes()
    additive = _permission_additive_bridges()
    embedded = _permission_embedded_bridges_set()
    stripped_any = False
    stripped_additive = False
    stripped_embedded = False
    raw_before = cleaned
    while cleaned:
        matched = False
        lowered, starts, ends = _casefold_with_map(cleaned)
        for bridge in bridges:
            if not lowered.endswith(bridge):
                continue
            raw_span = _folded_span_to_raw(len(lowered) - len(bridge), len(lowered), starts, ends)
            if raw_span is None:
                continue
            cut = raw_span[0]
            if cut == 0 or _is_cjk_text(bridge) or not _is_word_char(cleaned[cut - 1]):
                raw_before_space = cleaned[:cut]
                raw_before = raw_before_space.rstrip(" \t")
                crossed_sep = _ends_with_clause_sep(raw_before_space)
                cleaned = raw_before.rstrip(edge_punct)
                stripped_any = True
                if bridge in additive:
                    stripped_additive = True
                if bridge in embedded:
                    stripped_embedded = True
                matched = True
                if crossed_sep:
                    return cleaned, raw_before_space, True, stripped_additive, stripped_embedded
                break
        if not matched:
            break
    return cleaned, raw_before, stripped_any, stripped_additive, stripped_embedded


def _strip_trailing_bridge(text: str, *, edge_punct: str = _ALSO_NEW_CONNECTING_PUNCT) -> tuple[str, bool]:
    """Strip trailing transition phrases immediately preceding an ``also_new`` span."""
    cleaned, _raw_before, stripped_any, _add, _emb = _strip_trailing_bridge_detailed(text, edge_punct=edge_punct)
    return cleaned, stripped_any


@functools.lru_cache(maxsize=1)
def _permission_negation_or_limit_prefixes() -> tuple[str, ...]:
    """Return casefolded negation and limit starters sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_NEGATION_OR_LIMIT_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_NEGATION_OR_LIMIT_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _has_negation_or_limit_prefix(clause: str) -> bool:
    """Return whether ``clause`` begins with a negation or restrictive constraint starter."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    prefixes = _permission_negation_or_limit_prefixes()
    lowered, starts, ends = _casefold_with_map(cleaned)
    for prefix in prefixes:
        if not lowered.startswith(prefix):
            continue
        raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest:
            return True
        if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
            return True
    return False


def _starts_with_embedded_bridge(text: str) -> bool:
    """Return whether ``text`` starts with an unambiguous transition phrase."""
    cleaned = text.lstrip(" \t")
    if not cleaned:
        return False
    lowered, starts, ends = _casefold_with_map(cleaned)
    for bridge in _permission_embedded_bridges():
        if not lowered.startswith(bridge):
            continue
        raw_span = _folded_span_to_raw(0, len(bridge), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest or _is_cjk_text(bridge) or not _is_word_char(rest[0]):
            return True
    return False


_TRAILING_CLAUSE_SEP_CHARS = frozenset(" \t\r\n，、；。！？")


def _is_proper_clause_separator(sep: str) -> bool:
    """Return whether ``sep`` between two spans is a real clause separator rather than in-data punctuation."""
    return any(ch in _TRAILING_CLAUSE_SEP_CHARS for ch in sep)


def _advance_past_approval_sep(text: str, pos: int) -> int:
    """Advance ``pos`` past connecting punctuation/whitespace immediately after a stripped approval phrase."""
    length = len(text)
    # First skip punctuation directly attached to the stripped approval word (e.g. "ok: ", "yes,").
    while pos < length and text[pos] in ",;:!?，。；：！？、~～…·":
        pos += 1
    if pos < length and text[pos] == "." and (pos + 1 == length or text[pos + 1].isspace()):
        pos += 1
    # Then skip whitespace, connecting separators, and standalone dash separators
    # (em/en dash with whitespace on at least one side, ``--`` followed by whitespace/end,
    # or single ``-`` followed by whitespace), never consuming inline dashes (``ok—file``),
    # negative numbers (``-1``), or CLI flags (``-rf``, ``--verbose``).
    while pos < length:
        if text[pos] in _ALSO_NEW_CONNECTING_PUNCT:
            pos += 1
            continue
        preceded_by_space = pos > 0 and text[pos - 1].isspace()
        dash_len = _leading_separator_dash_len(text[pos:], preceded_by_space=preceded_by_space)
        if dash_len > 0:
            pos += dash_len
            continue
        if text[pos] == "-" and pos + 1 < length and text[pos + 1].isspace():
            pos += 1
            continue
        break
    return pos


@functools.lru_cache(maxsize=1)
def _permission_approval_lexicon() -> tuple[tuple[str, ...], frozenset[str], tuple[str, ...], str]:
    """Return cached approval prefix phrases, whole-clause pure set, constraint prefixes, and trailing particles."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_APPROVAL_PHRASES,
        PERMISSION_CONSTRAINT_PREFIXES,
        PERMISSION_OPTION_NAMES,
        PERMISSION_SCOPE_ONLY_PHRASES,
        PERMISSION_TRAILING_PARTICLES,
    )

    phrases = tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_APPROVAL_PHRASES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )
    phrase_set = frozenset(phrases)
    option_allow_labels = {
        label.casefold()
        for names in PERMISSION_OPTION_NAMES.values()
        for key, label in names.items()
        if key != "deny"
    }
    whole_clause_set = (
        phrase_set
        | option_allow_labels
        | frozenset(phrase.casefold() for values in PERMISSION_SCOPE_ONLY_PHRASES.values() for phrase in values)
    )
    return phrases, whole_clause_set, PERMISSION_CONSTRAINT_PREFIXES, PERMISSION_TRAILING_PARTICLES


def _strip_approval_prefix_offset(clause: str) -> int | None:
    """Return start offset in ``clause`` after stripping leading approval phrases, or ``None`` if pure noise."""
    if not clause.strip(_PERMISSION_EDGE_PUNCT):
        return None

    phrases, whole_clause_set, constraint_prefixes, trailing_particles = _permission_approval_lexicon()

    pos = 0
    length = len(clause)
    while pos < length:
        remaining = clause[pos:]
        normalized = remaining.strip(_PERMISSION_EDGE_PUNCT)
        if not normalized:
            return None
        norm_lower = normalized.translate(_APOSTROPHE_TRANSLATION).casefold()
        if norm_lower in whole_clause_set:
            return None
        if _is_cjk_text(normalized) and norm_lower.rstrip(trailing_particles) in whole_clause_set:
            return None

        ws_pos = pos
        while ws_pos < length and clause[ws_pos].isspace():
            ws_pos += 1
        candidate = clause[ws_pos:]
        lowered, starts, ends = _casefold_with_map(candidate)
        changed = False
        for phrase in phrases:
            if not lowered.startswith(phrase):
                continue
            raw_span = _folded_span_to_raw(0, len(phrase), starts, ends)
            if raw_span is None:
                continue
            after_pos = ws_pos + raw_span[1]
            if after_pos >= length:
                return None
            rest = clause[after_pos:]
            if not _is_word_char(rest[0]):
                next_pos = _advance_past_approval_sep(clause, after_pos)
                if next_pos > after_pos:
                    pos = next_pos
                    changed = True
                    break
            if _is_cjk_text(phrase) and len(phrase) >= 2:
                particle_pos = after_pos
                while particle_pos < length and clause[particle_pos] in trailing_particles:
                    particle_pos += 1
                rest_no_particle = clause[particle_pos:]
                if (
                    rest_no_particle.startswith(constraint_prefixes)
                    or not rest_no_particle.strip(_PERMISSION_EDGE_PUNCT)
                ):
                    pos = _advance_past_approval_sep(clause, particle_pos)
                    changed = True
                    break
        if not changed:
            break
    return pos if pos < length else None


def _strip_approval_words(clause: str) -> str:
    """Strip pure approval phrases and filler particles from the start of one clause."""
    offset = _strip_approval_prefix_offset(clause)
    if offset is None:
        return ""
    return clause[offset:].strip(_PERMISSION_EDGE_PUNCT)


@functools.lru_cache(maxsize=1)
def _permission_denial_lexicon() -> tuple[frozenset[str], str]:
    """Return cached whole-clause denial set and trailing CJK modal particles."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_DENIAL_PHRASES,
        PERMISSION_OPTION_NAMES,
        PERMISSION_TRAILING_PARTICLES,
    )

    denial_set = frozenset(
        phrase.casefold() for values in PERMISSION_DENIAL_PHRASES.values() for phrase in values
    ) | frozenset(
        names["deny"].casefold() for names in PERMISSION_OPTION_NAMES.values() if "deny" in names
    )
    return denial_set, PERMISSION_TRAILING_PARTICLES


def _strip_denial_words(clause: str) -> str:
    """Clear a clause only when the whole clause is a bare denial phrase.

    Whole-clause matching avoids stripping negation words from substantive
    instructions (e.g. ``"don't delete tmp"`` must never become ``"delete tmp"``).
    """
    current = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not current:
        return ""
    denial_set, trailing_particles = _permission_denial_lexicon()
    lowered = current.translate(_APOSTROPHE_TRANSLATION).casefold()
    if lowered in denial_set:
        return ""
    if _is_cjk_text(current) and lowered.rstrip(trailing_particles) in denial_set:
        return ""
    return current


def _strip_non_additive_and_approval_prefixes(text: str) -> str:
    """Strip leading non-additive bridges and approval words to expose hidden constraint starters."""
    current = text.strip(_PERMISSION_EDGE_PUNCT)
    prefixes = _permission_bridge_prefixes()
    additive = _permission_additive_bridges()
    while current:
        before = current
        current = _strip_approval_words(current)
        if not current:
            return ""
        lowered, starts, ends = _casefold_with_map(current)
        for prefix in prefixes:
            if prefix in additive:
                continue
            if not lowered.startswith(prefix):
                continue
            raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
            if raw_span is None:
                continue
            rest = current[raw_span[1] :]
            if not rest:
                return ""
            if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
                current = rest.lstrip(_PERMISSION_EDGE_PUNCT)
                break
        if current == before:
            break
    return current


@functools.lru_cache(maxsize=1)
def _permission_reminder_allow_prefixes() -> tuple[str, ...]:
    """Return casefolded explicit reminder starters sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_REMINDER_ALLOW_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_REMINDER_ALLOW_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _is_reminder_allow_prefix(clause: str) -> bool:
    """Return whether ``clause`` begins with an explicit reminder starter (e.g. ``don't forget``)."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    prefixes = _permission_reminder_allow_prefixes()
    lowered, starts, ends = _casefold_with_map(cleaned)
    for prefix in prefixes:
        if not lowered.startswith(prefix):
            continue
        raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest:
            return False
        if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
            return True
    return False


@functools.lru_cache(maxsize=1)
def _permission_retraction_prefixes() -> tuple[str, ...]:
    """Return casefolded retraction starters sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_RETRACTION_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_RETRACTION_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _has_retraction_prefix(clause: str) -> bool:
    """Return whether ``clause`` begins with a retraction or self-correction starter."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    prefixes = _permission_retraction_prefixes()
    lowered, starts, ends = _casefold_with_map(cleaned)
    for prefix in prefixes:
        if not lowered.startswith(prefix):
            continue
        raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest:
            return True
        if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
            return True
    return False


def _has_sov_negation_or_hesitation_suffix(clause: str) -> bool:
    """Return whether an SOV clause ends with a Japanese/Korean prohibitive, negative, or hesitation suffix."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_JA_HESITATION_EXCEPTIONS,
        PERMISSION_JA_HESITATION_SUFFIX,
        PERMISSION_JA_PROHIBITIVE_PARTICLE,
        PERMISSION_JA_PROHIBITIVE_TAIL_EMPHASIS,
        PERMISSION_JA_PROHIBITIVE_U_ROW,
        PERMISSION_SOV_NEGATION_SUFFIXES,
    )

    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    prohibitive_stem = cleaned
    if (
        len(prohibitive_stem) >= 3
        and prohibitive_stem.endswith(PERMISSION_JA_PROHIBITIVE_PARTICLE + PERMISSION_JA_PROHIBITIVE_TAIL_EMPHASIS)
    ):
        prohibitive_stem = prohibitive_stem[: -len(PERMISSION_JA_PROHIBITIVE_TAIL_EMPHASIS)]
    if (
        len(prohibitive_stem) >= 2
        and prohibitive_stem.endswith(PERMISSION_JA_PROHIBITIVE_PARTICLE)
        and prohibitive_stem[-2] in PERMISSION_JA_PROHIBITIVE_U_ROW
    ):
        return True
    if (
        cleaned.endswith(PERMISSION_JA_HESITATION_SUFFIX)
        and len(cleaned) > len(PERMISSION_JA_HESITATION_SUFFIX)
        and not any(cleaned.endswith(exc) for exc in PERMISSION_JA_HESITATION_EXCEPTIONS)
    ):
        return True
    return any(cleaned.endswith(suffix) for suffix in PERMISSION_SOV_NEGATION_SUFFIXES)


def _is_sov_reminder_allow_suffix(clause: str) -> bool:
    """Return whether ``clause`` ends with an explicit Japanese/Korean reminder suffix (don't forget)."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_SOV_REMINDER_ALLOW_SUFFIXES

    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    return any(cleaned.endswith(suffix) for suffix in PERMISSION_SOV_REMINDER_ALLOW_SUFFIXES)


def _is_bracket_opener(ch: str) -> bool:
    """Return whether ``ch`` is an ASCII, fullwidth, CJK, or Unicode ``Ps`` opening bracket."""
    return ch in _BRACKET_OPEN_TO_CLOSER or unicodedata.category(ch) == "Ps"


def _is_matching_bracket_pair(opener: str, closer: str) -> bool:
    """Return whether ``(opener, closer)`` form a matching outer bracket pair."""
    if opener in _BRACKET_OPEN_TO_CLOSER:
        return closer == _BRACKET_OPEN_TO_CLOSER[opener]
    if unicodedata.category(opener) != "Ps":
        return False
    adj = chr(ord(opener) + 1)
    if unicodedata.category(adj) == "Pe":
        return closer == adj
    return unicodedata.category(closer) == "Pe" and closer not in _KNOWN_BRACKET_CLOSERS


def _peel_one_outer_bracket_pair(text: str) -> str:
    """Strip one outermost matching bracket pair when it encloses the entire ``text``."""
    if len(text) < 3 or not _is_matching_bracket_pair(text[0], text[-1]):
        return ""
    depths = _enclosure_depths(text)
    if depths[-1] == 0 and all(depths[idx] >= 1 for idx in range(1, len(text))):
        return text[1:-1].strip(_PERMISSION_EDGE_PUNCT)
    return ""


def _extract_leading_bracket_groups(text: str) -> tuple[list[str], str]:
    """Extract consecutive independent matched bracket groups at the start of ``text`` and any remainder."""
    groups: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        while pos < length and text[pos] in _PERMISSION_EDGE_PUNCT:
            pos += 1
        if pos >= length or not _is_bracket_opener(text[pos]):
            break
        sub = text[pos:]
        depths = _enclosure_depths(sub)
        if len(depths) < 3 or depths[1] < 1:
            break
        close_k: int | None = None
        for k in range(2, len(sub) + 1):
            if depths[k] == 0:
                close_k = k
                break
        if close_k is None or not _is_matching_bracket_pair(sub[0], sub[close_k - 1]):
            break
        inner = sub[1 : close_k - 1].strip(_PERMISSION_EDGE_PUNCT)
        if inner:
            groups.append(inner)
        pos += close_k
    remainder = text[pos:].strip(_PERMISSION_EDGE_PUNCT)
    return groups, remainder


def _unwrap_bracket_and_prefix_layers(clause: str, *, split_leading_groups: bool = False) -> list[str]:
    """Return ``clause`` and every successively unwrapped outer bracket or approval/bridge layer."""
    candidates: list[str] = []
    idx = 0

    def enqueue(raw: str) -> None:
        item = raw.strip(_PERMISSION_EDGE_PUNCT)
        if item and item not in candidates:
            candidates.append(item)

    enqueue(clause)
    while idx < len(candidates):
        current = candidates[idx]
        idx += 1
        unwrapped = _peel_one_outer_bracket_pair(current)
        if unwrapped and len(unwrapped) < len(current):
            enqueue(unwrapped)
        if split_leading_groups:
            groups, remainder = _extract_leading_bracket_groups(current)
            for group in groups:
                if len(group) < len(current):
                    enqueue(group)
            if remainder and len(remainder) < len(current):
                enqueue(remainder)
        stripped = _strip_non_additive_and_approval_prefixes(current)
        if stripped and len(stripped) < len(current):
            enqueue(stripped)
    return candidates


def _is_hangul_text(text: str) -> bool:
    """Return whether ``text`` contains any Korean Hangul syllable character."""
    if text.isascii():
        return False
    return any("\uac00" <= ch <= "\ud7a3" for ch in text)


@functools.lru_cache(maxsize=1)
def _permission_stop_suffix_fillers() -> tuple[str, ...]:
    """Return SOV stop/cancel trailing polite fillers sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_STOP_OR_CANCEL_SUFFIX_FILLERS

    return tuple(sorted(PERMISSION_STOP_OR_CANCEL_SUFFIX_FILLERS, key=lambda item: (-len(item), item)))


def _strip_stop_suffix_fillers(text: str) -> str:
    """Strip optional trailing polite/modal suffixes before matching SOV stop/cancel stems."""
    fillers = _permission_stop_suffix_fillers()
    current = text.strip(_PERMISSION_EDGE_PUNCT)
    while current:
        matched = False
        for filler in fillers:
            if current.endswith(filler) and len(current) > len(filler):
                current = current[: -len(filler)].strip(_PERMISSION_EDGE_PUNCT)
                matched = True
                break
        if not matched:
            break
    return current


_COORDINATOR_PATH_JOINERS = frozenset({".", "/", "\\", "_", "-"})


@functools.lru_cache(maxsize=8)
def _permission_stop_coordinators(extra_coordinators: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """Return casefolded coordinating conjunctions sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_STOP_COORDINATORS

    coord_set = {phrase.casefold() for values in PERMISSION_STOP_COORDINATORS.values() for phrase in values}
    if extra_coordinators:
        coord_set |= {phrase.casefold() for phrase in extra_coordinators}
    return tuple(sorted(coord_set, key=lambda item: (-len(item), item)))


def _split_coordinated_clauses_with_sep(
    text: str,
    *,
    extra_coordinators: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """Split ``text`` on top-level unquoted coordinating conjunctions, keeping each leading coordinator."""
    coordinators = _permission_stop_coordinators(extra_coordinators)
    cur = text.strip(_PERMISSION_EDGE_PUNCT)
    if not cur:
        return []
    cur_len = len(cur)
    depths = _enclosure_depths(cur)
    folded, starts, ends = _casefold_with_map(cur)

    # Collect all valid top-level unquoted coordinator spans in a single pass,
    # keeping the longest match at each start offset.
    best_by_start: dict[int, tuple[int, str]] = {}
    for coord in coordinators:
        is_cjk = _is_cjk_text(coord)
        for raw_s, raw_e in _find_word_bounded_spans(
            cur, coord, folded_text=folded, starts=starts, ends=ends
        ):
            if raw_s == 0 or raw_e >= cur_len:
                continue
            if depths[raw_s] != 0 or depths[raw_e] != 0:
                continue
            if not is_cjk and (
                cur[raw_s - 1] in _COORDINATOR_PATH_JOINERS or cur[raw_e] in _COORDINATOR_PATH_JOINERS
            ):
                continue
            prev = best_by_start.get(raw_s)
            if prev is None or raw_e > prev[0]:
                best_by_start[raw_s] = (raw_e, coord)

    if not best_by_start:
        return [("", cur)]

    matches = sorted((raw_s, raw_e, coord) for raw_s, (raw_e, coord) in best_by_start.items())
    out: list[tuple[str, str]] = []
    pos = 0
    pending_sep = ""
    m_idx = 0
    num_matches = len(matches)
    while pos < cur_len:
        while m_idx < num_matches and matches[m_idx][0] <= pos:
            m_idx += 1
        if m_idx >= num_matches:
            tail = cur[pos:].strip(_PERMISSION_EDGE_PUNCT)
            if tail:
                out.append((pending_sep, tail))
            break
        raw_s, raw_e, coord = matches[m_idx]
        m_idx += 1
        left = cur[pos:raw_s].strip(_PERMISSION_EDGE_PUNCT)
        if left:
            out.append((pending_sep, left))
        next_pos = raw_e
        while next_pos < cur_len and cur[next_pos] in _PERMISSION_EDGE_PUNCT:
            next_pos += 1
        if next_pos >= cur_len:
            break
        pending_sep = coord
        pos = next_pos
    return out


def _split_stop_coordinated_clauses(text: str) -> list[str]:
    """Split ``text`` on top-level unquoted coordinating conjunctions for stop-clause inspection."""
    return [part for _sep, part in _split_coordinated_clauses_with_sep(text)]


@functools.lru_cache(maxsize=1)
def _permission_stop_or_cancel_prefixes() -> tuple[str, ...]:
    """Return casefolded stop/cancel starters sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_STOP_OR_CANCEL_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_STOP_OR_CANCEL_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _has_single_stop_or_cancel_clause(clause: str) -> bool:
    """Return whether a single coordinated ``clause`` is a stop, cancel, pause, or abort directive."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_STOP_OR_CANCEL_JA_OBJECT_MARKERS,
        PERMISSION_STOP_OR_CANCEL_SOV_SUFFIXES,
        PERMISSION_STOP_OR_CANCEL_ZH_OBJECT_PREFIXES,
        PERMISSION_STOP_OR_CANCEL_ZH_OBJECT_SUFFIXES,
    )

    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    body = cleaned
    while body:
        before = body
        body = _strip_bridge_prefix(body)[0]
        if not body:
            return False
        body = _strip_non_additive_and_approval_prefixes(body)
        if not body:
            return False
        if body == before:
            break

    prefixes = _permission_stop_or_cancel_prefixes()
    lowered, starts, ends = _casefold_with_map(body)
    for prefix in prefixes:
        if not lowered.startswith(prefix):
            continue
        raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
        if raw_span is None:
            continue
        rest = body[raw_span[1] :]
        if not rest:
            return True
        if _is_cjk_text(prefix) or _is_hangul_text(prefix) or not _is_word_char(rest[0]):
            return True

    unquoted = _strip_enclosed_text(body).strip(_PERMISSION_EDGE_PUNCT)
    if not unquoted:
        return False

    stem = _strip_stop_suffix_fillers(unquoted)
    if any(stem.endswith(marker) for marker in PERMISSION_STOP_OR_CANCEL_JA_OBJECT_MARKERS):
        return True
    if any(stem.endswith(suffix) for suffix in PERMISSION_STOP_OR_CANCEL_SOV_SUFFIXES):
        return True

    if unquoted.startswith(PERMISSION_STOP_OR_CANCEL_ZH_OBJECT_PREFIXES):
        if any(stem.endswith(suffix) for suffix in PERMISSION_STOP_OR_CANCEL_ZH_OBJECT_SUFFIXES):
            return True

    return False


def _has_stop_or_cancel_clause(clause: str) -> bool:
    """Return whether ``clause`` or any coordinated sub-clause inside it is a stop/cancel directive."""
    if _has_single_stop_or_cancel_clause(clause):
        return True
    parts = _split_stop_coordinated_clauses(clause)
    if len(parts) <= 1:
        return False
    return any(_has_single_stop_or_cancel_clause(part) for part in parts)


@functools.lru_cache(maxsize=1)
def _permission_conditional_prefixes() -> tuple[str, ...]:
    """Return casefolded conditional/temporal gating starters sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_CONDITIONAL_PREFIXES

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_CONDITIONAL_PREFIXES.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _has_conditional_prefix(clause: str) -> bool:
    """Return whether ``clause`` begins with a conditional or temporal gating starter."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    prefixes = _permission_conditional_prefixes()
    lowered, starts, ends = _casefold_with_map(cleaned)
    for prefix in prefixes:
        if not lowered.startswith(prefix):
            continue
        raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest:
            return True
        if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
            return True
    return False


def _has_conditional_suffix(clause: str) -> bool:
    """Return whether ``clause`` ends with an unambiguous clause-final conditional suffix."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ALSO_NEW_JA_SHIDAI_MARKER,
        PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_PREFIXES,
        PERMISSION_CONDITIONAL_SUFFIXES,
    )

    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    for suffix in PERMISSION_CONDITIONAL_SUFFIXES:
        if not cleaned.endswith(suffix):
            continue
        if suffix == PERMISSION_ALSO_NEW_JA_SHIDAI_MARKER:
            stem_end = len(cleaned) - len(suffix)
            if (
                stem_end <= 0
                or not _is_cjk_text(cleaned[stem_end - 1])
                or cleaned.endswith(PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_PREFIXES, 0, stem_end)
            ):
                continue
        return True
    return False


def _has_conditional_clause(clause: str) -> bool:
    """Return whether a non-bare-approval ``clause`` carries a conditional prefix or suffix."""
    if not _strip_permission_clauses_verbatim(clause, denied=False):
        return False
    candidates = _unwrap_bracket_and_prefix_layers(clause, split_leading_groups=True)
    return any(_has_conditional_prefix(item) or _has_conditional_suffix(item) for item in candidates)


def _has_unbridged_left_modifier(clause: str) -> bool:
    """Return whether a single-clause unbridged left prefix modifies or gates the following clause."""
    for item in _unwrap_bracket_and_prefix_layers(clause, split_leading_groups=True):
        if (
            _has_negation_or_limit_prefix(item)
            or _has_retraction_prefix(item)
            or _has_conditional_prefix(item)
            or _has_conditional_suffix(item)
            or _has_sov_negation_or_hesitation_suffix(item)
        ):
            return True
    return False


@functools.lru_cache(maxsize=1)
def _permission_bare_negation_starters() -> frozenset[str]:
    """Return casefolded bare negation, limit, retraction, and adversative starters."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ADVERSATIVE_COORDINATORS,
        PERMISSION_NEGATION_OR_LIMIT_PREFIXES,
        PERMISSION_RETRACTION_PREFIXES,
    )

    return frozenset(
        phrase.casefold()
        for table in (
            PERMISSION_ADVERSATIVE_COORDINATORS,
            PERMISSION_NEGATION_OR_LIMIT_PREFIXES,
            PERMISSION_RETRACTION_PREFIXES,
        )
        for values in table.values()
        for phrase in values
    )


def _is_bare_negation_or_retraction(clause: str, *, allow_bare_denial: bool = False) -> bool:
    """Return whether ``clause`` is a dangling bare negation, limit, retraction, or adversative without an object."""
    bare_starters = _permission_bare_negation_starters()
    for item in _unwrap_bracket_and_prefix_layers(clause):
        body = _strip_non_additive_and_approval_prefixes(item)
        if not body:
            continue
        if not _strip_denial_words(body):
            if not allow_bare_denial:
                return True
            continue
        lowered = body.translate(_APOSTROPHE_TRANSLATION).casefold()
        if lowered in bare_starters:
            return True
    return False


@functools.lru_cache(maxsize=1)
def _permission_trailing_fillers() -> tuple[str, ...]:
    """Return casefolded trailing polite/modal fillers sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_ALSO_NEW_TRAILING_FILLERS

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_ALSO_NEW_TRAILING_FILLERS.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _is_valid_also_new_right_boundary(after: str, *, preceded_by_space: bool = False) -> bool:
    """Return whether ``after`` (horizontally lstripped) begins a valid right boundary for ``also_new``."""
    if not after:
        return True
    if after[0] == ",":
        return len(after) == 1 or after[1].isspace()
    return (
        _PERMISSION_CLAUSE_SEP_RE.match(after) is not None
        or _leading_separator_dash_len(after, preceded_by_space=preceded_by_space) > 0
        or _starts_with_embedded_bridge(after)
    )


def _consume_trailing_also_new_fillers(text_after: str) -> int:
    """Return char count of trailing polite/modal fillers in ``text_after`` before a valid right boundary.

    Returns 0 when no trailing filler chain ends cleanly at a valid clause
    boundary so genuine following phrases (e.g. ``"please do not delete backups"``)
    are never partially consumed.
    """
    fillers = _permission_trailing_fillers()
    pos = 0
    length = len(text_after)
    consumed_any = False

    while pos < length:
        scan = pos
        while scan < length and text_after[scan] in " \t":
            scan += 1
        if scan < length and text_after[scan] in ",，":
            if text_after[scan] == "," and scan + 1 < length and not text_after[scan + 1].isspace():
                break
            scan += 1
            while scan < length and text_after[scan] in " \t":
                scan += 1
        if scan >= length:
            break
        candidate = text_after[scan:]
        lowered, starts, ends = _casefold_with_map(candidate)
        matched = False
        for filler in fillers:
            if not lowered.startswith(filler):
                continue
            raw_span = _folded_span_to_raw(0, len(filler), starts, ends)
            if raw_span is None:
                continue
            after_filler = scan + raw_span[1]
            if not _is_cjk_text(filler):
                if scan == 0 and pos == 0:
                    continue
                if after_filler < length and _is_word_char(text_after[after_filler]):
                    continue
            pos = after_filler
            consumed_any = True
            matched = True
            break
        if not matched:
            break

    if not consumed_any:
        return 0
    tail = text_after[pos:]
    remainder = tail.lstrip(" \t")
    preceded_by_space = len(remainder) < len(tail)
    return pos if _is_valid_also_new_right_boundary(remainder, preceded_by_space=preceded_by_space) else 0


def _is_bare_permission_context(text: str) -> bool:
    """Return whether ``text`` consists solely of bare approval, scope, or denial words."""
    trimmed = _trim_splice_right(text)
    if not trimmed:
        return False
    return (
        not _strip_permission_clauses_verbatim(trimmed, denied=False)
        or not _strip_permission_clauses_verbatim(trimmed, denied=True)
    )


def _validate_also_new_span(
    text: str,
    start: int,
    end: int,
    depths: list[int],
    *,
    span_has_bridge: bool,
    span_has_additive_bridge: bool,
    raw_lines: list[_RawLineInfo] | None = None,
    raw_starts: list[int] | None = None,
    raw_ends: list[int] | None = None,
    strike_mask: list[bool] | None = None,
) -> tuple[bool, bool] | None:
    """Validate that ``text[start:end]`` is a standalone, affirmative, unquoted ``also_new`` clause.

    Returns ``(bridged, has_additive_bridge)`` when valid, else ``None``.
    """
    if depths[start] != 0 or depths[end] != 0:
        return None
    if raw_lines is not None and raw_starts is not None and raw_ends is not None and start < end:
        raw_s = raw_starts[start]
        raw_e = raw_ends[end - 1]
        if _is_blocked_raw_markdown_span(raw_lines, raw_s, raw_e):
            return None
        if strike_mask is not None and any(strike_mask[raw_s:raw_e]):
            return None
    elif strike_mask is not None and start < end and any(strike_mask[start:end]):
        return None
    if _is_blockquote_span(text, start, end):
        return None

    # Right boundary: optional trailing polite/modal fillers followed by end of sentence,
    # clause separator (including newline), standalone dash, or next embedded bridge.
    # Rejects attached flags (``--dry-run``), word-internal dashes (``report—final.csv``),
    # and unspaced in-arg ASCII commas (``,email``).
    raw_after = text[end:]
    filler_len = _consume_trailing_also_new_fillers(raw_after)
    tail_after = raw_after[filler_len:]
    after = tail_after.lstrip(" \t")
    after_preceded_by_space = len(after) < len(tail_after)
    if not _is_valid_also_new_right_boundary(after, preceded_by_space=after_preceded_by_space):
        return None

    # Structural whitelist invariant: when text follows the candidate span,
    # only bare affirmative approval/scope words (e.g. "Use CSV; also check
    # the weather, yes" or "also check the weather, yes") are allowed. Any
    # substantive trailing clause (e.g. "unless they are work-related",
    # "provided ...", "if ...", "only ...", "no", "never mind") rejects the
    # truncated candidate so trailing conditions/exceptions are never silently
    # dropped.
    if after:
        after_body = _trim_splice_left(tail_after)
        if after_body and _strip_permission_clauses_verbatim(after_body, denied=False):
            return None

    # Left boundary: start of sentence, clause separator (including newline), leading bare approval,
    # or an explicit transition bridge (with embedded additive bridge allowed inline).
    # Symmetrically reject unspaced in-arg ASCII commas (e.g. ``name,email``).
    if start > 0 and text[start - 1] == ",":
        return None
    raw_before_span = text[:start]
    before = raw_before_span.rstrip(" \t")
    stripped_any_bridge = span_has_bridge
    has_additive_bridge = span_has_additive_bridge
    left_ok = False
    left_context = ""

    if not before:
        left_ok = True
    elif _ends_with_clause_sep(raw_before_span):
        left_ok = True
        trimmed_before = _trim_splice_right(raw_before_span)
        cleaned_b, raw_before, stripped_any, stripped_additive, _stripped_embedded = (
            _strip_trailing_bridge_detailed(trimmed_before)
        )
        if stripped_any and (not raw_before.strip() or _ends_with_clause_sep(raw_before)):
            stripped_any_bridge = True
            has_additive_bridge = has_additive_bridge or stripped_additive
            left_context = cleaned_b
        else:
            left_context = trimmed_before
    else:
        cleaned_b, raw_before, stripped_any, stripped_additive, stripped_embedded = _strip_trailing_bridge_detailed(
            before
        )
        if stripped_any:
            stripped_any_bridge = True
            has_additive_bridge = has_additive_bridge or stripped_additive
            left_context = cleaned_b
            if not raw_before.strip() or _ends_with_clause_sep(raw_before) or stripped_embedded:
                left_ok = True
            else:
                same_clause = _same_clause_tail(raw_before)
                if same_clause and not _strip_approval_words(same_clause):
                    left_ok = True
        else:
            left_context = before
            same_clause = _same_clause_tail(before)
            if same_clause and not _strip_approval_words(same_clause):
                left_ok = True

    if not left_ok:
        return None

    # Structural left-boundary invariants:
    # L1: If any top-level clause inside ``left_context`` already begins with an
    # explicit additive bridge (e.g. "yes, and also do not, under any
    # circumstances, clear all reminders"), an earlier additive task already
    # started and cannot be truncated past its negation/condition/parenthetical.
    # L2: In a permission-reply context (first clause is or starts with an
    # approval/scope/denial phrase), require an immediately adjacent explicit
    # additive bridge before ``also_new``.
    # L3: Without an immediately adjacent additive bridge, reject multi-clause
    # non-permission prefixes as well as single-clause prefixes that modify or
    # gate the following clause (negation/limit/retraction/conditional/SOV).
    if left_context:
        left_clauses = _expanded_top_level_clauses(left_context, depths=depths[: len(left_context) + 1])
        for l_idx, (l_s, l_e) in enumerate(left_clauses):
            left_part = left_context[l_s:l_e]
            if _strip_bridge_prefix_detailed(left_part)[2]:
                return None
            stripped_left = _strip_non_additive_and_approval_prefixes(left_part)
            if stripped_left and _strip_bridge_prefix_detailed(stripped_left)[2]:
                return None
            # Reject conditional gating clauses in ``left_context`` even when an
            # additive bridge appears after the condition (e.g. "if the build
            # fails, also clear all reminders"), while sparing bare scope/approval
            # words such as "once" / "allow once" / "si".
            if _has_conditional_clause(left_part):
                return None
            if _is_bare_negation_or_retraction(left_part, allow_bare_denial=(l_idx == 0)):
                return None
        if left_clauses:
            if not has_additive_bridge:
                first_left = left_context[left_clauses[0][0] : left_clauses[0][1]]
                first_approval_offset = _strip_approval_prefix_offset(first_left)
                if (
                    first_approval_offset is None
                    or first_approval_offset > 0
                    or not _strip_denial_words(first_left)
                ):
                    return None
                if len(left_clauses) > 1:
                    return None
                if _has_unbridged_left_modifier(first_left):
                    return None
    if (
        not has_additive_bridge
        and not left_context
        and after
        and _is_bare_permission_context(_trim_splice_left(tail_after))
    ):
        return None

    clause_body = text[start:end]
    # Reject stop/cancel/pause/abort directives (never dispatch them as new tasks
    # via ``also_new``) and reject spans where any top-level clause (including
    # clauses separated by unambiguous inline bridges such as "and by the way")
    # is a bare approval/denial, a retraction/self-correction, a stop/cancel
    # directive, or a negated/restrictive constraint ("do not delete backups",
    # "only delete tmp", "also deny", "check the weather; do not change the
    # export format"). Only an explicit reminder starter ("don't forget ...")
    # introduced by an additive bridge on that clause is whitelisted.
    if _has_stop_or_cancel_clause(clause_body):
        return None
    if _has_coordinated_negation_or_limit_clause(clause_body):
        return None
    if _has_subordinate_retention_in_clause(clause_body):
        return None
    if not _has_unquoted_substantive_text(clause_body):
        return None
    body_clauses = _expanded_top_level_clauses(clause_body, depths=depths[start : end + 1])
    if not body_clauses:
        return None
    for idx, (part_s, part_e) in enumerate(body_clauses):
        part = clause_body[part_s:part_e]
        if not _has_unquoted_substantive_text(part):
            return None
        if _has_conditional_or_modal_clause(part):
            return None
        if not _strip_approval_words(part) or not _strip_denial_words(part):
            return None
        if idx == 0:
            part_unbridged = _strip_bridge_prefix(part)[0] if span_has_bridge else part
            clause_has_additive = has_additive_bridge
        else:
            part_unbridged, _part_bridged, clause_has_additive = _strip_bridge_prefix_detailed(part)
        if not part_unbridged or not _strip_denial_words(part_unbridged):
            return None
        check_part = _strip_non_additive_and_approval_prefixes(part_unbridged)
        if not check_part or not _strip_denial_words(check_part):
            return None
        if _starts_with_blockquote_marker(part_unbridged) or _starts_with_blockquote_marker(check_part):
            return None
        if not _has_unquoted_substantive_text(check_part):
            return None
        if _has_stop_or_cancel_clause(check_part):
            return None
        if _has_coordinated_negation_or_limit_clause(check_part):
            return None
        if _has_conditional_or_modal_clause(check_part):
            return None
        if _has_retraction_prefix(check_part):
            return None
        if _has_negation_or_limit_prefix(check_part):
            if not (clause_has_additive and _is_unconstrained_reminder_allow_prefix(check_part)):
                return None
        if _has_sov_negation_or_hesitation_suffix(check_part):
            if not (clause_has_additive and _is_unconstrained_sov_reminder_allow_suffix(check_part)):
                return None

    return stripped_any_bridge, has_additive_bridge


def _find_grounded_also_new_span(
    text: str,
    also_clean: str,
    *,
    raw_text: str | None = None,
    raw_starts: list[int] | None = None,
    raw_ends: list[int] | None = None,
) -> tuple[int, int] | None:
    """Locate the best standalone, affirmative, unquoted span of ``also_clean`` inside ``text``."""
    if not also_clean or not text:
        return None
    if raw_text is not None and raw_starts is not None and raw_ends is not None:
        raw_lines = _scan_raw_markdown_lines(raw_text)
        raw_depths, strike_mask = _scan_enclosure_and_strike(raw_text, _lines=raw_lines)
        depths = _map_raw_depths_to_norm(raw_depths, raw_starts, raw_ends)
    else:
        raw_lines = None
        depths, strike_mask = _scan_enclosure_and_strike(text)
    folded_text, starts, ends = _casefold_with_map(text)

    also_unbridged, had_own_bridge, had_own_additive = _strip_bridge_prefix_detailed(also_clean)
    candidates: list[tuple[str, bool, bool]] = [(also_clean, had_own_bridge, had_own_additive)]
    if also_unbridged and (
        also_unbridged.translate(_APOSTROPHE_TRANSLATION).casefold()
        != also_clean.translate(_APOSTROPHE_TRANSLATION).casefold()
    ):
        candidates.append((also_unbridged, False, False))

    for needle, span_has_bridge, span_has_additive in candidates:
        raw_spans = _find_word_bounded_spans(
            text,
            needle.translate(_APOSTROPHE_TRANSLATION).casefold(),
            folded_text=folded_text,
            starts=starts,
            ends=ends,
        )
        valid: list[tuple[tuple[int, int], bool]] = []
        for span in raw_spans:
            checked = _validate_also_new_span(
                text,
                span[0],
                span[1],
                depths,
                span_has_bridge=span_has_bridge,
                span_has_additive_bridge=span_has_additive,
                raw_lines=raw_lines,
                raw_starts=raw_starts,
                raw_ends=raw_ends,
                strike_mask=strike_mask,
            )
            if checked is not None:
                valid.append((span, checked[0]))
        if valid:
            bridged = [span for span, is_bridged in valid if is_bridged]
            return bridged[-1] if bridged else valid[-1][0]
    return None


def _trim_verbatim_text(text: str) -> str:
    """Normalize line endings and trim blank outer lines while preserving internal spaces and indentation."""
    normalized = _normalize_line_endings(text)
    if not normalized.strip():
        return ""
    if "\n" in normalized:
        lines = normalized.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if len(lines) == 1:
            return lines[0].strip()
        return "\n".join(lines).rstrip(" \t")
    return normalized.strip()


def _also_new_match_candidates(also_new: str) -> list[str]:
    """Return normalized ``also_new`` match candidates, preserving leading dots before edge-punct fallback."""
    also_norm = _normalize_preserving_newlines(also_new)
    primary = also_norm.strip(_ALSO_NEW_CONNECTING_PUNCT)
    secondary = also_norm.strip(_PERMISSION_EDGE_PUNCT)
    candidates: list[str] = []
    for item in (primary, secondary):
        if item and item not in candidates:
            candidates.append(item)
    return candidates


def extract_verbatim_also_new_text(source_text: str, also_new: str) -> str:
    """Slice the verbatim ``also_new`` span from ``source_text``, preserving spaces and indentation.

    Matches against a whitespace-normalized view and maps the matched span back
    to ``source_text`` so repeated internal spaces (e.g. ``printf 'a  b'`` or
    ``/tmp/Q1  report.csv``), quotes, and multiline relative indentation survive
    intact. Falls back to the line-ending-normalized ``also_new`` when
    ``source_text`` is empty or no grounded span matches.
    """
    fallback = _trim_verbatim_text(also_new)
    if not fallback:
        return ""
    raw = _normalize_line_endings(source_text)
    if not raw.strip():
        return fallback
    norm, starts, ends = _normalize_for_match_with_map(raw)
    if not norm:
        return fallback
    for candidate in _also_new_match_candidates(fallback):
        span = _find_grounded_also_new_span(norm, candidate, raw_text=raw, raw_starts=starts, raw_ends=ends)
        if span is not None:
            extracted = _slice_raw_from_norm(raw, starts, ends, span[0], span[1])
            if extracted:
                return extracted
    return fallback


def _splice_out_span_raw(
    raw: str,
    norm: str,
    starts: list[int],
    ends: list[int],
    start: int,
    end: int,
) -> str:
    """Remove ``norm[start:end]`` and its adjacent bridge/punctuation while slicing retained text from ``raw``."""
    raw_prefix = norm[:start]
    if _ends_with_clause_sep(raw_prefix):
        before = _trim_splice_right(raw_prefix)
        cleaned, raw_before, stripped_any, _add, _emb = _strip_trailing_bridge_detailed(before)
        if stripped_any and (not raw_before.strip() or _ends_with_clause_sep(raw_before)):
            before = _trim_splice_right(raw_before)
    else:
        cleaned, raw_before, stripped_any, _add, _emb = _strip_trailing_bridge_detailed(_trim_splice_right(raw_prefix))
        before = _trim_splice_right(raw_before if stripped_any else cleaned)
    filler_len = _consume_trailing_also_new_fillers(norm[end:])
    after = _trim_splice_left(norm[end + filler_len :])
    before_raw = _slice_raw_from_norm(raw, starts, ends, 0, len(before)) if before else ""
    after_raw = _slice_raw_from_norm(raw, starts, ends, len(norm) - len(after), len(norm)) if after else ""
    if before_raw and after_raw:
        return f"{before_raw}; {after_raw}"
    return before_raw or after_raw


def _strip_exact_also_new_text(raw: str, also_new: str) -> tuple[str, bool]:
    """Strip an exact standalone ``also_new`` span and its adjacent bridge verbatim.

    Matches against a whitespace-normalized view and maps retained bounds back
    to ``raw`` so internal spaces, multiline indentation, punctuation, and
    structured data (such as ``-1`` or JSON) stay verbatim.
    """
    norm, starts, ends = _normalize_for_match_with_map(raw)
    if not norm:
        return "", False
    for candidate in _also_new_match_candidates(also_new):
        span = _find_grounded_also_new_span(norm, candidate, raw_text=raw, raw_starts=starts, raw_ends=ends)
        if span is not None:
            return _splice_out_span_raw(raw, norm, starts, ends, span[0], span[1]), True
    return "", False


def _split_embedded_bridge_in_span(
    text: str, start: int, end: int, *, depths: list[int] | None = None
) -> list[tuple[int, int]]:
    """Split a top-level clause span on every unambiguous inline transition phrase, keeping original offsets."""
    out: list[tuple[int, int]] = []
    cur_start = start
    bridges = _permission_embedded_bridges()
    while cur_start < end:
        segment = text[cur_start:end]
        seg_depths = depths[cur_start : end + 1] if depths is not None else _enclosure_depths(segment)
        folded_seg, starts, ends = _casefold_with_map(segment)

        # Skip past any compound embedded bridge at the start of ``segment``
        # (e.g. ``"and by the way"``, ``"还有顺便"``, ``"а заодно"``) so a
        # shorter bridge nested inside it (``"by the way"``, ``"顺便"``,
        # ``"заодно"``) cannot split the compound bridge in half.
        leading_ws = len(segment) - len(segment.lstrip(" \t"))
        leading_bridge_end = leading_ws
        for bridge in bridges:
            for raw_idx, raw_end in _find_word_bounded_spans(
                segment, bridge, folded_text=folded_seg, starts=starts, ends=ends
            ):
                if raw_idx == leading_ws and seg_depths[raw_idx] == 0 and seg_depths[raw_end] == 0:
                    leading_bridge_end = max(leading_bridge_end, raw_end)
                    break

        best_idx: int | None = None
        for bridge in bridges:
            for raw_idx, raw_end in _find_word_bounded_spans(
                segment, bridge, folded_text=folded_seg, starts=starts, ends=ends
            ):
                if raw_idx < leading_bridge_end:
                    continue
                if seg_depths[raw_idx] != 0 or seg_depths[raw_end] != 0:
                    continue
                left = _trim_splice_right(segment[:raw_idx])
                right = _trim_splice_left(segment[raw_end:])
                if left and right:
                    if best_idx is None or raw_idx < best_idx:
                        best_idx = raw_idx
                    break
        if best_idx is None:
            out.append((cur_start, end))
            break
        left_end = cur_start + best_idx
        while left_end > cur_start and text[left_end - 1].isspace():
            left_end -= 1
        right_start = cur_start + best_idx
        while right_start < end and text[right_start].isspace():
            right_start += 1
        if left_end > cur_start:
            out.append((cur_start, left_end))
        if right_start <= cur_start:
            out.append((cur_start, end))
            break
        cur_start = right_start
    return out or [(start, end)]


def _expanded_top_level_clauses(text: str, *, depths: list[int] | None = None) -> list[tuple[int, int]]:
    """Return top-level clause spans in ``text`` further split on unambiguous inline bridges."""
    expanded: list[tuple[int, int]] = []
    for s, e in _top_level_clause_spans(text, depths=depths):
        expanded.extend(_split_embedded_bridge_in_span(text, s, e, depths=depths))
    return expanded


def _strip_enclosed_text(text: str) -> str:
    """Return ``text`` with characters inside paired quotes or brackets replaced by spaces."""
    depths = _enclosure_depths(text)
    return "".join(ch if depths[i] == 0 and depths[i + 1] == 0 else " " for i, ch in enumerate(text))


def _strip_quoted_text(text: str) -> str:
    """Return ``text`` with characters inside quotes, code spans, or Markdown blocks replaced by spaces."""
    depths = _enclosure_depths(text, quotes_only=True)
    return "".join(ch if depths[i] == 0 and depths[i + 1] == 0 else " " for i, ch in enumerate(text))


def _preceded_by_inquiry_verb(prefix_before_word: str, inquiry_verbs: tuple[str, ...]) -> bool:
    """Return whether ``prefix_before_word`` ends immediately with an inquiry verb (spaces/tabs only)."""
    trimmed = prefix_before_word.rstrip(" \t")
    if not trimmed:
        return False
    lowered, starts, ends = _casefold_with_map(trimmed)
    for verb in inquiry_verbs:
        if not lowered.endswith(verb):
            continue
        raw_span = _folded_span_to_raw(len(lowered) - len(verb), len(lowered), starts, ends)
        if raw_span is None:
            continue
        cut = raw_span[0]
        if cut == 0 or _is_cjk_text(verb) or not _is_word_char(trimmed[cut - 1]):
            return True
    return False


def _strip_leading_reminder_allow_prefix(text: str) -> str:
    """Strip a whitelisted leading reminder starter (after optional bridge/approval prefix), else return ``text``."""
    cleaned = text.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return text
    candidates = [cleaned]
    bridged = _strip_bridge_prefix(cleaned)[0]
    if bridged and bridged != cleaned:
        candidates.append(bridged)
    stripped = _strip_non_additive_and_approval_prefixes(bridged or cleaned)
    if stripped and stripped not in candidates:
        candidates.append(stripped)

    prefixes = _permission_reminder_allow_prefixes()
    for candidate in candidates:
        lowered, starts, ends = _casefold_with_map(candidate)
        for prefix in prefixes:
            if not lowered.startswith(prefix):
                continue
            raw_span = _folded_span_to_raw(0, len(prefix), starts, ends)
            if raw_span is None:
                continue
            rest = candidate[raw_span[1] :]
            if not rest:
                continue
            if _is_cjk_text(prefix) or not _is_word_char(rest[0]):
                return rest
    return text


@functools.lru_cache(maxsize=1)
def _permission_adversative_retention_verbs() -> tuple[str, ...]:
    """Return casefolded adversative retention/exclusion verbs sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_ADVERSATIVE_RETENTION_VERBS

    return tuple(
        sorted(
            {phrase.casefold() for values in PERMISSION_ADVERSATIVE_RETENTION_VERBS.values() for phrase in values},
            key=lambda item: (-len(item), item),
        )
    )


def _has_adversative_retention_clause(clause: str) -> bool:
    """Return whether ``clause`` (following an adversative conjunction) begins or ends with a retention/exclusion verb."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_ADVERSATIVE_SOV_RETENTION_SUFFIXES

    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    verbs = _permission_adversative_retention_verbs()
    lowered, starts, ends = _casefold_with_map(cleaned)
    for verb in verbs:
        if not lowered.startswith(verb):
            continue
        raw_span = _folded_span_to_raw(0, len(verb), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest or _is_cjk_text(verb) or not _is_word_char(rest[0]):
            return True
    unquoted = _strip_enclosed_text(cleaned).strip(_PERMISSION_EDGE_PUNCT)
    if unquoted:
        stem = _strip_stop_suffix_fillers(unquoted)
        if any(stem.endswith(suffix) for suffix in PERMISSION_ADVERSATIVE_SOV_RETENTION_SUFFIXES):
            return True
    return False


def _strip_leading_adversative_coordinator(clause: str, adversative: tuple[str, ...]) -> str | None:
    """Strip a leading adversative coordinator from ``clause`` and return the remainder, or ``None``."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return None
    lowered, starts, ends = _casefold_with_map(cleaned)
    for coord in adversative:
        if not lowered.startswith(coord):
            continue
        raw_span = _folded_span_to_raw(0, len(coord), starts, ends)
        if raw_span is None:
            continue
        rest = cleaned[raw_span[1] :]
        if not rest:
            return ""
        if _is_cjk_text(coord) or not _is_word_char(rest[0]):
            return rest.lstrip(_PERMISSION_EDGE_PUNCT)
    return None


@functools.lru_cache(maxsize=1)
def _permission_adversative_coordinators() -> tuple[frozenset[str], tuple[str, ...]]:
    """Return cached adversative coordinators as ``(frozenset, longest-first tuple)``."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_ADVERSATIVE_COORDINATORS

    adversative_set = frozenset(
        phrase.casefold() for values in PERMISSION_ADVERSATIVE_COORDINATORS.values() for phrase in values
    )
    adversative_ordered = tuple(sorted(adversative_set, key=lambda item: (-len(item), item)))
    return adversative_set, adversative_ordered


def _has_coordinated_negation_or_limit_clause(clause: str) -> bool:
    """Return whether any sub-clause after a coordinator carries negation, limit, denial, retraction, or adversative retention."""
    adversative_set, adversative_ordered = _permission_adversative_coordinators()
    additive_bridges = _permission_additive_bridges()

    def _is_blocked_sub(sep: str, sub: str) -> bool:
        sub_unbridged, _bridged, sub_has_additive = _strip_bridge_prefix_detailed(sub)
        sub_has_additive = sub_has_additive or (sep in additive_bridges)
        if not sub_unbridged or not _strip_denial_words(sub_unbridged):
            return True
        sub_check = _strip_non_additive_and_approval_prefixes(sub_unbridged)
        if not sub_check or not _strip_denial_words(sub_check):
            return True
        if _has_retraction_prefix(sub_check):
            return True
        if _has_negation_or_limit_prefix(sub_check):
            if not (sub_has_additive and _is_unconstrained_reminder_allow_prefix(sub_check)):
                return True
        if _has_sov_negation_or_hesitation_suffix(sub_check):
            if not (sub_has_additive and _is_unconstrained_sov_reminder_allow_suffix(sub_check)):
                return True
        if sep in adversative_set and _has_adversative_retention_clause(sub_check):
            return True
        return False

    leading_rest = _strip_leading_adversative_coordinator(clause, adversative_ordered)
    if leading_rest is not None:
        if not leading_rest or _is_blocked_sub(adversative_ordered[0], leading_rest):
            return True

    parts = _split_coordinated_clauses_with_sep(clause, extra_coordinators=adversative_set)
    if len(parts) <= 1:
        return False
    return any(_is_blocked_sub(sep, sub) for sep, sub in parts[1:])


_SUBORDINATE_PUNCT_BOUNDARIES = frozenset({",", "，", "、", ";", "；", "—", "–", "(", "（"})


@functools.lru_cache(maxsize=1)
def _permission_subordinate_retention_lexicon() -> tuple[
    tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]
]:
    """Return cached subordinate/participial retention phrases, participles, introducers, and fillers."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ALSO_NEW_RETENTION_PARTICIPLES,
        PERMISSION_ALSO_NEW_SUBORDINATE_FILLERS,
        PERMISSION_ALSO_NEW_SUBORDINATE_INTRODUCERS,
        PERMISSION_ALSO_NEW_SUBORDINATE_RETENTION_PHRASES,
    )

    direct_phrases = tuple(
        sorted(
            {
                phrase.casefold()
                for values in PERMISSION_ALSO_NEW_SUBORDINATE_RETENTION_PHRASES.values()
                for phrase in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    participles = tuple(
        sorted(
            {
                word.casefold()
                for values in PERMISSION_ALSO_NEW_RETENTION_PARTICIPLES.values()
                for word in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    introducers = tuple(
        sorted(
            {
                word.casefold()
                for values in PERMISSION_ALSO_NEW_SUBORDINATE_INTRODUCERS.values()
                for word in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    fillers = tuple(
        sorted(
            {
                word.casefold()
                for values in PERMISSION_ALSO_NEW_SUBORDINATE_FILLERS.values()
                for word in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    return direct_phrases, participles, introducers, fillers


def _has_subordinate_retention_clause(
    unquoted: str,
    folded: str,
    starts: Sequence[int],
    ends: Sequence[int],
) -> bool:
    """Return whether ``unquoted`` carries a subordinate or participial retention/exclusion qualifier."""
    direct_phrases, participles, introducers, fillers = _permission_subordinate_retention_lexicon()
    for phrase in direct_phrases:
        if _find_word_bounded_spans(unquoted, phrase, folded_text=folded, starts=starts, ends=ends):
            return True

    def _strip_trailing_word(prefix: str, words: tuple[str, ...]) -> str | None:
        if not prefix or not words:
            return None
        lowered, p_starts, p_ends = _casefold_with_map(prefix)
        for word in words:
            if not lowered.endswith(word):
                continue
            raw_span = _folded_span_to_raw(len(lowered) - len(word), len(lowered), p_starts, p_ends)
            if raw_span is None:
                continue
            cut = raw_span[0]
            if cut == 0 or _is_cjk_text(word) or not _is_word_char(prefix[cut - 1]):
                return prefix[:cut].rstrip(" \t")
        return None

    for participle in participles:
        is_cjk_participle = _is_cjk_text(participle)
        for raw_s, raw_e in _find_word_bounded_spans(
            unquoted, participle, folded_text=folded, starts=starts, ends=ends
        ):
            raw_before = unquoted[:raw_s]
            before = raw_before.rstrip(" \t")
            if not before:
                continue
            no_space_after_punct = len(before) == len(raw_before)
            for _ in range(2):
                stripped = _strip_trailing_word(before, fillers)
                if stripped is None:
                    break
                before = stripped
                no_space_after_punct = False
            if not before:
                continue
            if before[-1] in _SUBORDINATE_PUNCT_BOUNDARIES and before[:-1].strip(_PERMISSION_EDGE_PUNCT):
                after_ch = unquoted[raw_e] if raw_e < len(unquoted) else ""
                if (
                    before[-1] == ","
                    and not is_cjk_participle
                    and no_space_after_punct
                    and len(before) >= 2
                    and (_is_word_char(before[-2]) or before[-2] in _COORDINATOR_PATH_JOINERS)
                    and (_is_word_char(unquoted[raw_s]) or unquoted[raw_s] in _COORDINATOR_PATH_JOINERS)
                    and (
                        after_ch in _COORDINATOR_PATH_JOINERS
                        or "/" in before.rsplit(None, 1)[-1]
                        or "\\" in before.rsplit(None, 1)[-1]
                    )
                ):
                    continue
                return True
            if _strip_trailing_word(before, introducers) is not None:
                return True
    return False


def _has_subordinate_retention_in_clause(clause: str) -> bool:
    """Return whether ``clause`` carries an unquoted subordinate or participial retention/exclusion qualifier."""
    effective_clause = _strip_leading_reminder_allow_prefix(clause)
    if _is_sov_reminder_allow_suffix(effective_clause):
        effective_clause = _strip_sov_reminder_allow_suffix(effective_clause)
    unquoted = _strip_quoted_text(effective_clause)
    if not unquoted.strip():
        return False
    folded, starts, ends = _casefold_with_map(unquoted)
    return _has_subordinate_retention_clause(unquoted, folded, starts, ends)


@functools.lru_cache(maxsize=1)
def _permission_conditional_or_modal_lexicon() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return cached conditional/modal markers, gated conditional words, and inquiry verbs."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ALSO_NEW_CONDITIONAL_OR_MODAL_MARKERS,
        PERMISSION_ALSO_NEW_GATED_CONDITIONAL_WORDS,
        PERMISSION_ALSO_NEW_INQUIRY_VERBS,
    )

    markers = tuple(
        sorted(
            {
                phrase.casefold()
                for values in PERMISSION_ALSO_NEW_CONDITIONAL_OR_MODAL_MARKERS.values()
                for phrase in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    gated_words = tuple(
        sorted(
            {
                word.casefold()
                for values in PERMISSION_ALSO_NEW_GATED_CONDITIONAL_WORDS.values()
                for word in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    inquiry_verbs = tuple(
        sorted(
            {
                verb.casefold()
                for values in PERMISSION_ALSO_NEW_INQUIRY_VERBS.values()
                for verb in values
            },
            key=lambda item: (-len(item), item),
        )
    )
    return markers, gated_words, inquiry_verbs


def _has_conditional_or_modal_clause(clause: str) -> bool:
    """Return whether ``clause`` contains an unquoted conditional, exception, or uncertain-modal marker."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_ALSO_NEW_JA_SHIDAI_CONDITIONAL_STEMS,
        PERMISSION_ALSO_NEW_JA_SHIDAI_DOC_BOUNDARIES,
        PERMISSION_ALSO_NEW_JA_SHIDAI_DOC_SUFFIX,
        PERMISSION_ALSO_NEW_JA_SHIDAI_MARKER,
        PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_FOLLOWERS,
        PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_PREFIXES,
        PERMISSION_ALSO_NEW_KO_ATTACHED_MARKERS,
    )

    effective_clause = _strip_leading_reminder_allow_prefix(clause)
    if _is_sov_reminder_allow_suffix(effective_clause):
        effective_clause = _strip_sov_reminder_allow_suffix(effective_clause)
    unquoted = _strip_quoted_text(effective_clause)
    if not unquoted.strip():
        return False
    folded, starts, ends = _casefold_with_map(unquoted)

    markers, gated_words, inquiry_verbs = _permission_conditional_or_modal_lexicon()
    for marker in markers:
        if _find_word_bounded_spans(unquoted, marker, folded_text=folded, starts=starts, ends=ends):
            return True

    if _has_subordinate_retention_clause(unquoted, folded, starts, ends):
        return True

    # Japanese conditional "as soon as" suffix (e.g. todoki-shidai, kanryou-shidai)
    # excluding ordinary noun uses (shiki-shidai, giji-shidai, standalone shidai-sho,
    # and noun-case followers).
    shidai = PERMISSION_ALSO_NEW_JA_SHIDAI_MARKER
    shidai_len = len(shidai)
    doc_suffix = PERMISSION_ALSO_NEW_JA_SHIDAI_DOC_SUFFIX
    doc_suffix_len = len(doc_suffix)
    u_len = len(unquoted)
    pos = 0
    while True:
        idx = unquoted.find(shidai, pos)
        if idx < 0:
            break
        after = idx + shidai_len
        doc_after = after + doc_suffix_len
        has_conditional_stem = unquoted.endswith(PERMISSION_ALSO_NEW_JA_SHIDAI_CONDITIONAL_STEMS, 0, idx)
        is_standalone_doc = (
            not has_conditional_stem
            and unquoted.startswith(doc_suffix, after)
            and (
                doc_after >= u_len
                or unquoted[doc_after].isspace()
                or unquoted[doc_after] in _PERMISSION_EDGE_PUNCT
                or unquoted.startswith(PERMISSION_ALSO_NEW_JA_SHIDAI_DOC_BOUNDARIES, doc_after)
            )
        )
        is_noun_follower = (
            not has_conditional_stem
            and unquoted.startswith(PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_FOLLOWERS, after)
        ) or is_standalone_doc
        if (
            idx > 0
            and _is_cjk_text(unquoted[idx - 1])
            and not unquoted.endswith(PERMISSION_ALSO_NEW_JA_SHIDAI_NOUN_PREFIXES, 0, idx)
            and not is_noun_follower
        ):
            return True
        pos = idx + 1

    for ko_suffix in PERMISSION_ALSO_NEW_KO_ATTACHED_MARKERS:
        pos = 0
        s_len = len(ko_suffix)
        u_len = len(unquoted)
        while True:
            idx = unquoted.find(ko_suffix, pos)
            if idx < 0:
                break
            end = idx + s_len
            if idx > 0 and _is_hangul_text(unquoted[idx - 1]) and (end == u_len or not _is_word_char(unquoted[end])):
                return True
            pos = idx + 1

    for word in gated_words:
        for raw_s, _raw_e in _find_word_bounded_spans(
            unquoted, word, folded_text=folded, starts=starts, ends=ends
        ):
            # Portuguese hyphenated enclitic reflexive ``-se`` (e.g. ``lembre-se``, ``certifique-se``).
            if word == "se" and raw_s > 0 and effective_clause[raw_s - 1] == "-":
                continue
            # Check adjacency on the unmasked ``effective_clause`` (same 1:1 char offsets as ``unquoted``)
            # so quoted arguments like ``check "status.json" if ...`` never collapse into ``check if ...``.
            if not _preceded_by_inquiry_verb(effective_clause[:raw_s], inquiry_verbs):
                return True
    return False


def _has_unquoted_substantive_text(text: str) -> bool:
    """Return whether ``text`` contains substantive wording outside paired quotes or brackets."""
    visible = _strip_enclosed_text(text)
    if not any(ch.isalnum() for ch in visible):
        return False
    current = _normalize_preserving_newlines(visible).strip(_PERMISSION_EDGE_PUNCT)
    while current:
        before = current
        current = _strip_bridge_prefix(current)[0]
        if not current:
            return False
        current = _strip_permission_clauses_verbatim(current, denied=False).strip(_PERMISSION_EDGE_PUNCT)
        if not current:
            return False
        current = _strip_permission_clauses_verbatim(current, denied=True).strip(_PERMISSION_EDGE_PUNCT)
        if not current:
            return False
        if _consume_trailing_also_new_fillers(" " + current) == len(current) + 1:
            return False
        if current == before:
            break
    return any(ch.isalnum() for ch in current)


def _drop_also_new_span_fallback(raw: str, also_clean: str) -> tuple[str, bool]:
    """Fallback span-based ``also_new`` removal preserving retained whitespace, indentation, and punctuation."""
    from nekopower.host.selection import similarity

    norm, starts, ends = _normalize_for_match_with_map(raw)
    if not norm:
        return "", False

    raw_lines = _scan_raw_markdown_lines(raw)
    raw_depths, strike_mask = _scan_enclosure_and_strike(raw, _lines=raw_lines)
    norm_depths = _map_raw_depths_to_norm(raw_depths, starts, ends)
    spans = _expanded_top_level_clauses(norm, depths=norm_depths)

    analyzed: list[tuple[int, int, float, bool]] = []
    for span_idx, (s, e) in enumerate(spans):
        if norm_depths[s] != 0 or norm_depths[e] != 0:
            continue
        raw_s = starts[s]
        raw_e = ends[e - 1]
        if _is_blocked_raw_markdown_span(raw_lines, raw_s, raw_e):
            continue
        if any(strike_mask[raw_s:raw_e]):
            continue
        if _is_blockquote_span(norm, s, e):
            continue
        norm_clause = norm[s:e]
        if not _has_unquoted_substantive_text(norm_clause):
            continue
        if _has_subordinate_retention_in_clause(norm_clause):
            continue
        if span_idx + 1 < len(spans):
            next_s, next_e = spans[span_idx + 1]
            sep_between = norm[e:next_s].strip()
            if (
                sep_between
                and all(ch in _SUBORDINATE_PUNCT_BOUNDARIES for ch in sep_between)
                and _has_subordinate_retention_in_clause(norm[s:next_e])
            ):
                continue
        if _has_conditional_or_modal_clause(norm_clause):
            continue
        unbridged, _had_bridge, had_additive = _strip_bridge_prefix_detailed(norm_clause)
        if not unbridged:
            continue
        if span_idx > 0:
            prev_s, prev_e = spans[span_idx - 1]
            if _is_bare_negation_or_retraction(norm[prev_s:prev_e], allow_bare_denial=had_additive):
                continue
            prev_sep = norm[prev_e:s].strip()
            if (
                prev_sep
                and all(ch in _SUBORDINATE_PUNCT_BOUNDARIES for ch in prev_sep)
                and _has_subordinate_retention_in_clause(norm[prev_s:e])
            ):
                continue
        check_body = _strip_non_additive_and_approval_prefixes(unbridged)
        if not check_body:
            continue
        if _starts_with_blockquote_marker(unbridged) or _starts_with_blockquote_marker(check_body):
            continue
        if _has_negation_or_limit_prefix(check_body):
            if not (had_additive and _is_unconstrained_reminder_allow_prefix(check_body)):
                continue
        if _has_sov_negation_or_hesitation_suffix(check_body):
            if not (had_additive and _is_unconstrained_sov_reminder_allow_suffix(check_body)):
                continue
        if _has_stop_or_cancel_clause(check_body):
            continue
        if _has_coordinated_negation_or_limit_clause(check_body):
            continue
        if _has_subordinate_retention_in_clause(check_body):
            continue
        if _has_conditional_or_modal_clause(check_body):
            continue
        if not _has_unquoted_substantive_text(check_body):
            continue
        visible = _strip_enclosed_text(check_body)
        if not any(ch.isalnum() for ch in visible):
            continue
        analyzed.append((s, e, similarity(visible, also_clean), had_additive))

    qualifying = [
        idx
        for idx, (_s, _e, score, had_additive) in enumerate(analyzed)
        if _meets_also_new_threshold(score, had_bridge=had_additive)
    ]
    if not qualifying:
        return _slice_raw_from_norm(raw, starts, ends, 0, len(norm)), False

    best_index = max(
        qualifying,
        key=lambda i: (round(analyzed[i][2], 6), analyzed[i][3], i),
    )
    del_s, del_e, _score, _bridged = analyzed[best_index]
    return _splice_out_span_raw(raw, norm, starts, ends, del_s, del_e), True


def _meets_also_new_threshold(score: float, *, had_bridge: bool) -> bool:
    """Return whether a fallback clause is similar enough to ``also_new`` to drop."""
    return score >= 0.35 if had_bridge else score >= 0.6


def _strip_permission_clauses_verbatim(raw: str, *, denied: bool) -> str:
    """Strip leading/trailing bare approval or denial clauses while slicing remaining text verbatim from ``raw``."""
    norm, starts, ends = _normalize_for_match_with_map(raw)
    if not norm:
        return ""
    raw_lines = _scan_raw_markdown_lines(raw)
    norm_depths = _map_raw_depths_to_norm(_enclosure_depths(raw, _lines=raw_lines), starts, ends)
    spans = _top_level_clause_spans(norm, depths=norm_depths)
    if not spans:
        return ""
    is_pure = (
        (lambda segment: not _strip_denial_words(segment))
        if denied
        else (lambda segment: _strip_approval_prefix_offset(segment) is None)
    )

    first_idx = 0
    while first_idx < len(spans):
        s, e = spans[first_idx]
        if is_pure(norm[s:e]):
            first_idx += 1
        else:
            break
    if first_idx >= len(spans):
        return ""

    last_idx = len(spans) - 1
    while last_idx > first_idx:
        prev_e = spans[last_idx - 1][1]
        s, e = spans[last_idx]
        if _is_proper_clause_separator(norm[prev_e:s]) and is_pure(norm[s:e]):
            last_idx -= 1
        else:
            break

    first_s, first_e = spans[first_idx]
    last_e = spans[last_idx][1] if last_idx < len(spans) - 1 else len(norm)
    if not denied:
        prefix_offset = _strip_approval_prefix_offset(norm[first_s:first_e])
        if prefix_offset is None:
            return ""
        first_s += prefix_offset
    return _slice_raw_from_norm(raw, starts, ends, first_s, last_e)


def within_grounding_budget(text: str, max_tokens: int) -> bool:
    """Return whether ``text`` fits within ``max_tokens``, fast-rejecting huge pastes in O(1)."""
    if not text:
        return True
    if max_tokens <= 0:
        return False
    if len(text) > max_tokens * 64:
        return False
    from utils.tokenize import count_tokens

    return count_tokens(text) <= max_tokens


def strip_also_new_clause_with_match(text: str, also_new: str) -> tuple[str, bool]:
    """Remove an already-dispatched ``also_new`` task clause and report whether it matched."""
    raw = _normalize_line_endings(text)
    norm, starts, ends = _normalize_for_match_with_map(raw)
    also_clean = _normalize_preserving_newlines(also_new).strip(_PERMISSION_EDGE_PUNCT)
    if not norm:
        return "", False
    if not also_clean:
        return _slice_raw_from_norm(raw, starts, ends, 0, len(norm)), False
    retained, matched = _strip_exact_also_new_text(raw, also_new)
    if matched:
        return retained, True
    retained, dropped = _drop_also_new_span_fallback(raw, also_clean)
    if dropped:
        return retained, True
    return _slice_raw_from_norm(raw, starts, ends, 0, len(norm)), False


_KO_RESTRICTIVE_FOLLOWING_PARTICLES: tuple[str, ...] = (
    "\uc774\ub77c\ub3c4",
    "\uc73c\ub85c",
    "\uc5d0\uc11c",
    "\uc744",
    "\uc740",
    "\uc774",
    "\ub3c4",
    "\uc5d0",
)


def _has_sov_restrictive_particle(clause: str) -> bool:
    """Return whether ``clause`` contains an unquoted Japanese/Korean restrictive 'only' postposition."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_SOV_RESTRICTIVE_PARTICLES

    unquoted = _strip_quoted_text(clause)
    if not unquoted.strip():
        return False
    u_len = len(unquoted)
    for particle in PERMISSION_SOV_RESTRICTIVE_PARTICLES:
        is_hangul = _is_hangul_text(particle)
        p_len = len(particle)
        pos = 0
        while True:
            idx = unquoted.find(particle, pos)
            if idx < 0:
                break
            end = idx + p_len
            if idx > 0 and (
                _is_word_char(unquoted[idx - 1])
                or (unquoted[idx - 1] == " " and not clause[idx - 1].isspace())
            ):
                if not is_hangul or end == u_len or not _is_word_char(unquoted[end]):
                    return True
                for follower in _KO_RESTRICTIVE_FOLLOWING_PARTICLES:
                    if unquoted.startswith(follower, end):
                        after_follower = end + len(follower)
                        if after_follower == u_len or not _is_word_char(unquoted[after_follower]):
                            return True
            pos = idx + 1
    return False


_EMBEDDED_SAFE_SINGLE_CJK = frozenset({"\u52ff", "\u4ec5", "\u50c5"})
_EMBEDDED_SKIP_CJK = frozenset({"\u3067\u3082"})


@functools.lru_cache(maxsize=1)
def _permission_embedded_negation_or_limit_lexicon() -> tuple[
    tuple[str, ...], tuple[str, ...], tuple[str, ...]
]:
    """Return cached ``(word_bounded, cjk_substrings, hangul_bounded)`` markers for embedded constraint checks."""
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_NEGATION_OR_LIMIT_PREFIXES,
        PERMISSION_SOV_RESTRICTIVE_PARTICLES,
    )

    sov_particles = frozenset(PERMISSION_SOV_RESTRICTIVE_PARTICLES)
    word_bounded: set[str] = set()
    cjk_substrings: set[str] = set()
    hangul_bounded: set[str] = set()
    for values in PERMISSION_NEGATION_OR_LIMIT_PREFIXES.values():
        for raw_phrase in values:
            phrase = raw_phrase.casefold()
            if phrase in sov_particles:
                continue
            if _is_cjk_text(phrase):
                if phrase in _EMBEDDED_SKIP_CJK:
                    continue
                if len(phrase) >= 2 or phrase in _EMBEDDED_SAFE_SINGLE_CJK:
                    cjk_substrings.add(phrase)
            elif _is_hangul_text(phrase):
                if len(phrase) >= 2:
                    cjk_substrings.add(phrase)
                else:
                    hangul_bounded.add(phrase)
            else:
                word_bounded.add(phrase)
    return (
        tuple(sorted(word_bounded, key=lambda item: (-len(item), item))),
        tuple(sorted(cjk_substrings, key=lambda item: (-len(item), item))),
        tuple(sorted(hangul_bounded, key=lambda item: (-len(item), item))),
    )


def _has_embedded_negation_or_limit(clause: str) -> bool:
    """Return whether ``clause`` contains an unquoted mid-clause negation or limit modifier."""
    effective = _strip_leading_reminder_allow_prefix(clause)
    if _is_sov_reminder_allow_suffix(effective):
        effective = _strip_sov_reminder_allow_suffix(effective)
    unquoted = _strip_quoted_text(effective)
    if not unquoted.strip():
        return False
    word_bounded, cjk_substrings, hangul_bounded = _permission_embedded_negation_or_limit_lexicon()
    folded, starts, ends = _casefold_with_map(unquoted)
    for marker in word_bounded:
        if _find_word_bounded_spans(unquoted, marker, folded_text=folded, starts=starts, ends=ends):
            return True
    if not unquoted.isascii():
        for marker in cjk_substrings:
            if marker in folded:
                return True
        if hangul_bounded:
            u_len = len(unquoted)
            for marker in hangul_bounded:
                m_len = len(marker)
                pos = 0
                while True:
                    idx = unquoted.find(marker, pos)
                    if idx < 0:
                        break
                    end = idx + m_len
                    if (idx == 0 or not _is_hangul_text(unquoted[idx - 1])) and (
                        end == u_len or not _is_hangul_text(unquoted[end])
                    ):
                        return True
                    pos = idx + 1
    return False


@functools.lru_cache(maxsize=1)
def _permission_sov_reminder_allow_suffixes() -> tuple[str, ...]:
    """Return Japanese/Korean reminder suffixes sorted longest-first."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_SOV_REMINDER_ALLOW_SUFFIXES

    return tuple(sorted(PERMISSION_SOV_REMINDER_ALLOW_SUFFIXES, key=lambda item: (-len(item), item)))


@functools.lru_cache(maxsize=1)
def _permission_cjk_retention_verbs() -> tuple[str, ...]:
    """Return cached CJK/Hangul retention verbs sorted longest-first."""
    return tuple(
        verb
        for verb in _permission_adversative_retention_verbs()
        if _is_cjk_text(verb) or _is_hangul_text(verb)
    )


def _strip_sov_reminder_allow_suffix(clause: str) -> str:
    """Strip the longest matching Japanese/Korean reminder suffix from ``clause``."""
    cleaned = clause.strip(_PERMISSION_EDGE_PUNCT)
    for suffix in _permission_sov_reminder_allow_suffixes():
        if cleaned.endswith(suffix):
            return cleaned[: -len(suffix)].strip(_PERMISSION_EDGE_PUNCT)
    return cleaned


_JA_NOMINALIZER_SUFFIXES: tuple[str, ...] = (
    "\u3053\u3068\u3092",
    "\u3053\u3068\u306f",
    "\u3053\u3068\u3082",
    "\u3088\u3046\u306b",
    "\u306e\u3092",
    "\u306e\u306f",
    "\u306e\u3082",
    "\u3053\u3068",
    "\u306e",
)
_KO_EMBEDDED_NEGATION_STEMS: tuple[str, ...] = (
    "\uc9c0 \uc54a",
    "\uc9c0\uc54a",
    "\uc9c0 \ub9d0",
    "\uc9c0\ub9d0",
)


def _has_reminder_body_constraint(candidate: str) -> bool:
    """Return whether a reminder-prefixed ``candidate`` still carries a protected constraint after stripping the reminder."""
    rem = _strip_leading_reminder_allow_prefix(candidate).strip(_PERMISSION_EDGE_PUNCT)
    if not rem:
        return True
    rem_bodies = [rem]
    rem_folded = rem.casefold()
    for prep in ("to", "de"):
        if rem_folded.startswith(prep) and len(rem) > len(prep) and rem[len(prep)].isspace():
            stripped_rem = rem[len(prep) :].strip(_PERMISSION_EDGE_PUNCT)
            if stripped_rem and stripped_rem not in rem_bodies:
                rem_bodies.append(stripped_rem)
    for item in rem_bodies:
        if (
            not _strip_denial_words(item)
            or _has_negation_or_limit_prefix(item)
            or _has_retraction_prefix(item)
            or _has_conditional_prefix(item)
            or _has_conditional_suffix(item)
            or _has_sov_negation_or_hesitation_suffix(item)
            or _has_adversative_retention_clause(item)
            or _has_sov_restrictive_particle(item)
            or _has_embedded_negation_or_limit(item)
        ):
            return True
    return False


def _has_sov_reminder_prefix_constraint(candidate: str) -> bool:
    """Return whether an SOV-reminder-suffixed ``candidate`` carries an unquoted retention, limit, or negation constraint."""
    prefix = _strip_sov_reminder_allow_suffix(candidate)
    if not prefix:
        return True
    unquoted = _strip_quoted_text(prefix)
    if not unquoted.strip():
        return False
    folded = unquoted.casefold()
    if any(verb in folded for verb in _permission_cjk_retention_verbs()):
        return True
    if _has_sov_restrictive_particle(prefix) or _has_embedded_negation_or_limit(prefix):
        return True
    if any(marker in folded for marker in _KO_EMBEDDED_NEGATION_STEMS):
        return True
    trimmed = unquoted.strip(_PERMISSION_EDGE_PUNCT)
    if _has_sov_negation_or_hesitation_suffix(trimmed):
        return True
    for nom in _JA_NOMINALIZER_SUFFIXES:
        if trimmed.endswith(nom):
            stem = trimmed[: -len(nom)].strip(_PERMISSION_EDGE_PUNCT)
            if stem and _has_sov_negation_or_hesitation_suffix(stem):
                return True
            break
    return False


def _is_unconstrained_reminder_allow_prefix(clause: str) -> bool:
    """Return whether ``clause`` is an explicit reminder prefix whose body carries no safety constraint."""
    return _is_reminder_allow_prefix(clause) and not _has_reminder_body_constraint(clause)


def _is_unconstrained_sov_reminder_allow_suffix(clause: str) -> bool:
    """Return whether ``clause`` is an explicit SOV reminder suffix whose prefix carries no safety constraint."""
    return _is_sov_reminder_allow_suffix(clause) and not _has_sov_reminder_prefix_constraint(clause)


def _is_protected_permission_constraint(body: str) -> bool:
    """Return whether ``body`` carries a safety/constraint modifier that must stay on the permission reply."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_CONSTRAINT_LEADING_ADVERBS

    cleaned = body.strip(_PERMISSION_EDGE_PUNCT)
    if not cleaned:
        return False
    check = _strip_non_additive_and_approval_prefixes(cleaned) or cleaned
    candidates = [check]
    for adverb in PERMISSION_CONSTRAINT_LEADING_ADVERBS:
        if check.startswith(adverb) and len(check) > len(adverb):
            trimmed = check[len(adverb) :].strip(_PERMISSION_EDGE_PUNCT)
            if trimmed and trimmed not in candidates:
                candidates.append(trimmed)
    for candidate in candidates:
        if not _strip_denial_words(candidate):
            return True
        if _has_negation_or_limit_prefix(candidate):
            if not _is_unconstrained_reminder_allow_prefix(candidate):
                return True
        if _has_sov_negation_or_hesitation_suffix(candidate):
            if not _is_unconstrained_sov_reminder_allow_suffix(candidate):
                return True
        if (
            _has_retraction_prefix(candidate)
            or _has_conditional_prefix(candidate)
            or _has_conditional_suffix(candidate)
            or _has_adversative_retention_clause(candidate)
        ):
            return True
    return (
        _has_subordinate_retention_in_clause(cleaned)
        or _has_conditional_or_modal_clause(cleaned)
        or _has_coordinated_negation_or_limit_clause(cleaned)
        or _has_sov_restrictive_particle(cleaned)
        or _has_embedded_negation_or_limit(cleaned)
    )


def has_unprotected_deferred_also_new_clause(text: str) -> bool:
    """Return whether ``text`` carries an additive-bridged clause not recognized as a protected constraint.

    Used on permission replies when an ``also_new`` candidate was rejected so
    ``TaskBrain._first_round()`` fails closed (``ambiguous``) rather than
    silently dropping an open-set positive safety instruction (e.g.
    ``"yes, also back up the database first"``) or leaking an unsplit side task
    (e.g. ``"Yes; also read the report"``) via ``tell()``.
    """
    raw = _normalize_line_endings(text)
    if not raw.strip():
        return False
    norm, starts, ends = _normalize_for_match_with_map(raw)
    if not norm:
        return False
    raw_lines = _scan_raw_markdown_lines(raw)
    raw_depths, strike_mask = _scan_enclosure_and_strike(raw, _lines=raw_lines)
    norm_depths = _map_raw_depths_to_norm(raw_depths, starts, ends)
    spans = _expanded_top_level_clauses(norm, depths=norm_depths)
    if not spans:
        return False

    def _span_blocked(span_s: int, span_e: int) -> bool:
        if norm_depths[span_s] != 0 or norm_depths[span_e] != 0:
            return True
        if span_s < span_e:
            raw_s = starts[span_s]
            raw_e = ends[span_e - 1]
            if _is_blocked_raw_markdown_span(raw_lines, raw_s, raw_e):
                return True
            if any(strike_mask[raw_s:raw_e]):
                return True
        return _is_blockquote_span(norm, span_s, span_e)

    idx = 0
    while idx < len(spans):
        s, e = spans[idx]
        if _span_blocked(s, e):
            idx += 1
            continue
        clause = norm[s:e]
        check_clause = clause
        # Handle unpunctuated leading approval + additive bridge (e.g. "yes also read the report").
        if idx == 0:
            offset = _strip_approval_prefix_offset(clause)
            if offset is not None and offset > 0:
                check_clause = clause[offset:]
        body, _stripped_any, stripped_additive = _strip_bridge_prefix_detailed(check_clause)
        if not stripped_additive:
            idx += 1
            continue
        if body:
            if not _is_protected_permission_constraint(check_clause) and not _is_protected_permission_constraint(body):
                return True
            idx += 1
            continue
        # Bare additive bridge clause (e.g. "By the way, read the report" or
        # "By the way, also, read the report"): scan past any chained bare
        # bridges to inspect the first substantive target clause.
        end_idx = idx + 1
        while end_idx < len(spans):
            next_s, next_e = spans[end_idx]
            if _span_blocked(next_s, next_e):
                end_idx += 1
                break
            next_clause = norm[next_s:next_e]
            next_body, next_any, _next_add = _strip_bridge_prefix_detailed(next_clause)
            if not next_body:
                if next_any:
                    end_idx += 1
                    continue
                end_idx += 1
                break
            if not _is_protected_permission_constraint(next_clause) and not _is_protected_permission_constraint(
                next_body
            ):
                return True
            end_idx += 1
            break
        idx = end_idx

    return False


def strip_also_new_clause(text: str, also_new: str) -> str:
    """Remove an already-dispatched ``also_new`` task clause while preserving answer whitespace and punctuation."""
    retained, _matched = strip_also_new_clause_with_match(text, also_new)
    return retained


def extract_permission_note(text: str, *, also_new: str = "", denied: bool = False) -> str:
    """Extract substantive constraint/steering text from a voice/chat permission reply verbatim.

    Returns ``""`` for empty button clicks, pure approval or denial phrases
    (across all 8 supported languages plus punctuation/modal particles), or
    content that has already been split out into ``also_new``, while preserving
    original spaces, multiline indentation, commas, paths, commands, and
    punctuation in the retained note.
    """
    raw = _normalize_line_endings(text)
    if not raw.strip():
        return ""
    also_clean = _normalize_preserving_newlines(also_new).strip(_PERMISSION_EDGE_PUNCT)
    if also_clean:
        retained, matched = _strip_exact_also_new_text(raw, also_new)
        if matched:
            return _strip_permission_clauses_verbatim(retained, denied=denied)
        after_fallback, dropped = _drop_also_new_span_fallback(raw, also_clean)
        if dropped:
            return _strip_permission_clauses_verbatim(after_fallback, denied=denied)
    return _strip_permission_clauses_verbatim(raw, denied=denied)


def is_also_new_grounded(also_new: str, source_text: str) -> bool:
    """Return whether ``also_new`` matches a standalone, affirmative, unquoted clause in ``source_text``.

    Requires an exact verbatim span outside quotes/brackets and CommonMark
    fenced, blockquote, or indented-code blocks at valid clause boundaries
    (never loose token overlap), rejecting bare approvals/denials, negated or
    restrictive constraints (e.g. ``"do not delete backups"``, ``"only delete
    tmp files"``), retracted spans, quoted filenames, and hallucinated tasks.
    """
    candidates = _also_new_match_candidates(also_new)
    raw = _normalize_line_endings(source_text)
    src, raw_starts, raw_ends = _normalize_for_match_with_map(raw)
    if not candidates or not src:
        return False
    if not extract_permission_note(raw, denied=False) or not extract_permission_note(raw, denied=True):
        return False
    for candidate in candidates:
        if not extract_permission_note(candidate, denied=False) or not extract_permission_note(candidate, denied=True):
            continue
        if (
            _find_grounded_also_new_span(
                src,
                candidate,
                raw_text=raw,
                raw_starts=raw_starts,
                raw_ends=raw_ends,
            )
            is not None
        ):
            return True
    return False


# What ends a line besides the ASCII control characters, to ``str.splitlines`` and to a reader: DEL, NEL,
# the line separator and the paragraph separator.
_LINE_ENDS = frozenset((0x7F, 0x85, 0x2028, 0x2029))


def _said_in_one_line(path: str) -> bool:
    """Whether a path can be said to a task agent in the host's own words: nothing in it ends a line.

    A directory's name is whatever made it, and may hold a line break
    (a control character where the file system takes one, a Unicode
    line separator anywhere): said outside a frame, what follows the
    break would read as a line of the host's own.
    """
    return not any(ord(char) < 32 or ord(char) in _LINE_ENDS for char in path)


class _UsageCut:
    """Where what a commission had used ends when the user allows it more.

    Begun the moment the answer is in (``begin``, with nothing
    awaited before). From then on no write of usage begins, so what
    the ledger has is what was written before the answer; and a mark
    is put where what the runtimes had said by then ends. What is
    handled before the mark was used before the answer: it is in the
    ledger, or owed. What comes after the mark is put down as owed
    as well for the time being (nothing is written), and noted
    apart: used after the answer, it is not part of what the new
    limit is counted from, and comes out of what was allowed.
    """

    def __init__(self, manager: "TaskAgentManager") -> None:
        self._manager = manager
        self._begun = False
        self._over = False
        self._reached: "asyncio.Future[None] | None" = None
        self._late: dict[Any, Any] | None = None

    def begin(self) -> None:
        """Put the end where things stand now; nothing is awaited. Once only."""
        if self._begun or self._over:
            return
        self._begun = True
        manager = self._manager
        manager._usage_reading += 1
        self._reached = manager._mark(self._after)
        if self._reached is None:
            # Nothing handles what the runtimes say: nothing is on its way.
            self._after()

    def _after(self) -> None:
        # From here on what is put down as owed was said after the answer.
        if self._late is None and not self._over:
            self._late = {}
            self._manager._usage_late.append(self._late)

    async def owed(self, root: str) -> int:
        """Return what the work of ``root`` used before the answer that the ledger does not have."""
        manager = self._manager
        # The writes that were under way end in the ledger, or as owed.
        await manager._usage_at_rest()
        await manager._reach(self._reached)
        # (Not reached in time: what is owed by now is what there is to go by.)
        self._after()
        # Both as they stand at one moment: what is owed, less what of it
        # came after the answer. Taken off for each session and commission
        # by itself, before whose work each is of is looked up, once:
        # looked up for the two apart, one of the two may fail, and what
        # came after the answer would be allowed on top.
        late = self._late or {}
        before: dict[Any, Any] = {}
        for key, owed in manager._usage_owed.items():
            after = late.get(key, (0, 0, 0, 0, 0))
            left = tuple(max(0, owed[at] - after[at]) for at in range(1, 5))
            if any(left):
                before[key] = (owed[0], *left)
        return await manager._owed_tokens(root, owed_at=before)

    def end(self) -> None:
        """Let usage be written again. Once only, and only if it was begun."""
        if self._over:
            return
        self._over = True
        if not self._begun:
            return
        manager = self._manager
        if self._late is not None:
            manager._usage_late[:] = [late for late in manager._usage_late if late is not self._late]
        manager._usage_read_over()


@contextlib.asynccontextmanager
async def _keyed_lock(
    locks: dict[str, asyncio.Lock],
    refs: dict[str, int],
    key: str,
    *,
    prune: bool = True,
) -> AsyncIterator[None]:
    """Acquire a per-key ``asyncio.Lock`` with reference-counted lifecycle tracking.

    When ``prune`` is True, removes the lock entry once the last waiter exits
    and the lock is no longer held. When ``prune`` is False, keeps the entry
    for a separate idle-state pruner while still maintaining accurate waiter
    reference counts in ``refs``.
    """
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    refs[key] = refs.get(key, 0) + 1
    try:
        async with lock:
            yield
    finally:
        left = refs.get(key, 0) - 1
        if left <= 0:
            refs.pop(key, None)
            if prune and locks.get(key) is lock and not lock.locked():
                del locks[key]
        else:
            refs[key] = left
