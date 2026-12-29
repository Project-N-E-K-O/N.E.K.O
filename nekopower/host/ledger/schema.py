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

"""Schema DDL, data models, row decoders, pure helpers, and connection lifecycle for ``nekopower.host.ledger``.

Domain 1 of the ``nekopower.host.ledger`` package split: owns the SQLite DDL,
constants, frozen dataclasses, pure helpers, package logger, and
``SchemaLifecycleMixin`` (listeners, connection setup, schema migrations,
reconcile, stop-owed sidecar, and single-writer executor transactions).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, TypeVar

from nekopower.host import ledger as _ledger_facade
from nekopower.host.inbound_state import INBOUND_STATE_COLUMNS, INBOUND_STATE_INDEXES
from nekopower.runtime.reported import after, kept_of, told_by_now, whole_of

logger = logging.getLogger("nekopower.host.ledger")

T = TypeVar("T")

STATUSES: tuple[str, ...] = (
    "queued",
    "working",
    "waiting_user",
    "done",
    "blocked",
    "failed",
    "cancelled",
)
# Statuses in which a commission still counts as under way.
ACTIVE_STATUSES: frozenset[str] = frozenset({"queued", "working", "waiting_user", "blocked"})
# Statuses in which someone is working on it right now and holds a slot.
RUNNING_STATUSES: frozenset[str] = frozenset({"working", "waiting_user"})
# Statuses of a commission its session is still at work on: being worked on
# (also resting, which is ``working`` with nobody at it until it is woken),
# waiting for a place, or waiting for the user. A stuck commission (``blocked``)
# is not: it is taken up again only when somebody says more of it.
UNDER_WAY_STATUSES: frozenset[str] = frozenset({"queued", "working", "waiting_user"})
ENDED_STATUSES: frozenset[str] = frozenset({"done", "failed", "cancelled", "blocked"})
_ENDED_MARKS = ", ".join("?" for _ in ENDED_STATUSES)

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    # Waiting for the user before it ever started: asked whether another
    # member is to do it beside the busy one it waits for (``TaskAgentManager._beside``).
    # Stuck before it ever started: the runtime it was asked to run in cannot take it.
    "queued": frozenset({"working", "waiting_user", "blocked", "failed", "cancelled"}),
    # Queued again when its idle session was closed while its own task agents
    # worked, and one of their results is to take it up again.
    "working": frozenset({"waiting_user", "queued", "done", "blocked", "failed", "cancelled"}),
    # Queued when its session was closed while it waited and the answer
    # finds no free place. Stuck as a queued one is, where nothing of its session is left.
    "waiting_user": frozenset({"working", "queued", "blocked", "failed", "cancelled"}),
    # Blocked and failed commissions can be taken up again: the task agent's
    # transcript is on disk. That of a failed one is removed 30 days after
    # the commission last changed (``SpaceKeeper``); taken up after that, it
    # starts over in its working directory. That of a blocked one stays.
    # Queued again when no task agent place is free to take them up at once.
    "blocked": frozenset({"working", "queued", "failed", "cancelled"}),
    "failed": frozenset({"working", "queued"}),
    "done": frozenset(),
    # Stopped stays stopped.
    "cancelled": frozenset(),
}

# The statuses nothing leads out of: a commission that is stuck (``ENDED_STATUSES`` has that too) may be taken up again.
FINAL_STATUSES: frozenset[str] = frozenset(status for status, onward in ALLOWED_TRANSITIONS.items() if not onward)

SESSION_STATUSES: tuple[str, ...] = ("idle", "running", "waiting", "compacting", "closed", "cleared")
# Open in a runtime, or kept for an answer: only a host process that runs
# can have a session so. What an earlier one left so is closed on opening.
LIVE_SESSION_STATUSES: frozenset[str] = frozenset({"idle", "running", "waiting", "compacting"})
# "project": the leader of a project, for one character; a project has one
# or none. "line": a member of a project, which works on the commissions
# that are the project's; a project may have several. "single": of one
# commission that belongs to no project, and of what follows it up.
# "child": of a task agent that another task agent started. "fork": made
# from another session by copying what was said in it (``forked_from``).
# "dialogue": a 1-per-session messenger task agent bound to a conversation
# channel (main dialogue, future messaging channels) via ``channel_bindings``.
# "outside": one the user began in another program and goes on with here
# (design ``08``). It is the user's own: a page shows it as any task agent's,
# and nobody but the user says anything in it. So no work is given to it, no
# other session reads it or writes to it, it joins no project, and it is not
# reviewed.
SESSION_KIND_DIALOGUE = "dialogue"
SESSION_KIND_OUTSIDE = "outside"
SESSION_KINDS: tuple[str, ...] = ("project", "line", "single", "child", "fork", SESSION_KIND_DIALOGUE, SESSION_KIND_OUTSIDE)
# The kinds of session whose preset can be changed after they are made
# (``Ledger.change_preset``): the ones that last and do work of their own.
# Not a project's leader (whether a session leads or works is not a matter
# of its preset), not a task agent another one started (it is over with its
# part, and what it may do was settled with whoever started it), not a copy
# (it is opened as the session it was copied from), and not a dialogue session.
PRESET_CHANGED_KINDS: frozenset[str] = frozenset({"line", "single"})
# Who changes a preset: the user, a task agent (its own, or as a project's
# leader), or a rule of the host.
PRESET_CHANGERS: tuple[str, ...] = ("user", "session", "host")
# The kinds of session that are a task agent's own, one that lasts (``Agent``): a
# project's leader, a member of a project, one of a commission that belongs to no
# project, or a dialogue session bound to a channel. Not a task agent another one
# started (it is over with its part), not a copy (it is the session it was copied
# from, once more).
AGENT_KINDS: tuple[str, ...] = ("project", "line", "single", SESSION_KIND_DIALOGUE, SESSION_KIND_OUTSIDE)
# Those of them that are shelved for having been out of use for long: a leader
# and a dialogue session are not, nor is one of another program, which is there
# to be gone on with for as long as that program has it.
# Any of ``AGENT_KINDS`` is dismissed and recalled, a leader as well: its
# project is then without one until the user recalls it or has another made.
SHELVED_KINDS: frozenset[str] = frozenset({"line", "single"})
# How a task agent that takes no work stands (``Agent.shelved``): ``dismissed``
# by the user; ``idle`` for one whose last commission was over long ago
# (``SESSION_SINGLE_LIFETIME_DAYS``). "" for one that takes work.
SHELVED: tuple[str, ...] = ("", "idle", "dismissed")
# What is on record of a task agent itself (``agent_events``). ``model_set``:
# the user set which model it is sent to, or took that away again.
# ``merged``: it took over what another did, which is no task agent any more.
# ``level_up``: it has done enough to reach a level (``growth.py``).
AGENT_EVENT_KINDS: tuple[str, ...] = ("duty_changed", "dismissed", "recalled", "model_set", "merged", "level_up", "renamed")
# Rows of ``events`` that only the journal of a session reads (``nekopower.host.journal``):
# where a turn and a reply begin, a thought, a question as it is put, a runtime's plan and
# notices, that a request of it failed and it tries again (``retrying``), that what the user said
# is with the agent or given up (``waits_no_more``), and that a session changed; and one that is asked for by name: how much work the
# commission took so far (``work``), as a runtime tells that says nothing of its requests.
# Whatever else reads the events of a commission reads them without these (``Ledger.events``,
# ``_read_latest_tool_calls_conn``), and is handed what it was handed before they were written.
JOURNAL_ONLY_EVENT_TYPES: tuple[str, ...] = (
    "turn_start", "reply_start", "thinking", "thinking_end", "asked", "plan", "notice", "session_changed",
    "moved_to_session", "work", "retrying", "taken_back", "waits_no_more",
)
# What only the journal reads of a row others read as well (of a call: what it was on, how its output
# ends, what of it is kept whole, how much came before a piece; of the end of a commission: which
# rows are of what the user said and it was not told, and what was handed over with it; of an answer:
# the question it is to; of what the user said: that it is still to be heard, and what it answers). Left out by ``Ledger.events`` likewise.
JOURNAL_ONLY_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {"_tail", "_full", "_subject", "_detail", "_steps", "_after", "_untold", "_question", "_made", "_waits", "_again", "_earlier", "_said_at", "_asked"}
)
# What the rows of a session itself are put under, in place of a commission (``events.commission_id``):
# that it changed (``session_changed``), a summary of it made while no commission was under way, and
# how full its context is, as a runtime tells that says nothing of its requests (``context``).
# No commission has such an id, so nothing that reads by commission comes upon them.
SESSION_ROWS_PREFIX = "session:"
# The columns of a session that a page shows of it, one way or another: a change of one of them
# is put on record (``Ledger._session_changed``), so that what is shown says how new it is.
SHOWN_SESSION_COLUMNS: frozenset[str] = frozenset(
    {
        "name", "status", "kind", "project", "workdir", "runtime", "wanted_runtime", "title", "duty", "summary",
        "preset", "model_slot", "model_name", "model_ident", "model_set", "compacted_at", "seat",
        "account", "partners",
    }
)
# The kinds her commissions of a project are worked on in, one after the other.
PROJECT_KINDS: tuple[str, ...] = ("project", "line")
# The preset a session has when whoever makes it names none, by its kind
# (``templates.py`` has what each preset is). A member that nobody named a
# preset for is one that works and may start others, like a session of one
# commission. A copy has one that is no template: it is opened as the
# session it was copied from, and reads only.
PRESET_OF_KIND: dict[str, str] = {
    "project": "boss",
    "line": "general",
    "single": "general",
    "child": "worker",
    "fork": "shadow",
    SESSION_KIND_DIALOGUE: "messenger",
    SESSION_KIND_OUTSIDE: "general",
}
# Who wrote a line of a session's card: whoever made the session, the review
# of a commission worked on in it, the session itself (in a report), or the
# user. Empty for a line nobody wrote. In that order of standing: a line is
# written over only by one who stands no lower than whoever wrote it
# (``_CARD_STANDING``). So what the user wrote is the user's, and what the
# session said of itself a review leaves alone.
CARD_AUTHORS: tuple[str, ...] = ("creator", "review", "self", "user")
_CARD_STANDING: dict[str, int] = {"": 0, "creator": 0, "review": 0, "self": 1, "user": 2}
# The lines a session writes itself: what it takes, and no other.
CARD_SELF_WRITTEN: frozenset[str] = frozenset({"duty"})
# The lines of a card, each with a column of its own that says who wrote it
# (``<line>_by``).
CARD_FIELDS: tuple[str, ...] = ("title", "duty", "summary")

# "session": filed for a session that another session wrote to while no
# commission was under way in it; what was written is what it is about.
# "ask": a copy of a session answers a question another session asked it
# (``ask_session``); a commission under the one that asked.
# "console": filed by the user for one session, in the agency (``NekoPowerHost.commission_in_session``).
SOURCES: tuple[str, ...] = ("dispatch", "promised", "task_agent", "session", "ask", "cron", "console")
# What these commissions were given is not the user's words, nor said for them: another session, a schedule, or whoever started them wrote it.
GIVEN_BY_OTHERS: frozenset[str] = frozenset({"task_agent", "session", "ask", "cron"})
ROUTES: tuple[str, ...] = ("plugin", "task_agent")

# "note": what a task agent wrote to another session. "done": the host
# telling the sender that the turn its note began is over. (That no such
# word came in time is told from the wake request that says so, with no
# message of its own.)
# "ask": a question one session asked another (``ask_session``). Kept only to
# count what a session may ask: it is never handed over, and is written as
# delivered (a copy of the other session answers it).
MESSAGE_KINDS: tuple[str, ...] = ("note", "done", "ask")
MESSAGE_STATUSES: tuple[str, ...] = ("queued", "delivered", "void")
# "message": a row of ``messages`` is to be handed over. "timer": a task
# agent asked to be woken then. "notice_expiry": the sender of a note that
# asked to be told when it was dealt with is told that it waited in vain.
# "external": something outside the host asks (kept for later; nothing
# writes it).
WAKE_REASONS: tuple[str, ...] = ("message", "timer", "notice_expiry", "external")
WAKE_STATUSES: tuple[str, ...] = ("pending", "fired", "void")
# Who said what is on its way to a task agent (``ToTell``): the user, more of its work, the answer to
# what it asked, or to leave what it is at for something else; another session or the host as a
# notice; a task agent it started, handing back; a session it asked something; or the host, passing on
# what others found (the brief of a leader, what a copy of its session did, a check that failed).
TO_TELL_KINDS = frozenset({"said", "answer", "redirect", "note", "child", "asked", "host"})
TO_TELL_BY_THE_USER = frozenset({"said", "answer", "redirect"})
# What a commission may ask the user that is answered in words, which its task agent is told: a report
# that needs an answer, and what is put with ``ask_user_question``. (Whatever else is asked is
# answered with a choice, which goes to whoever asked.)
QUESTIONS_ANSWERED_IN_WORDS = frozenset({"report", "questions"})
# ``waiting`` until the task agent has it: ``taken`` into its conversation, ``acted`` on (it had begun
# to, though nothing says that it took it), or ``void`` (nobody is told it any more). None of the last
# three is ever left again.
TO_TELL_STATES = frozenset({"waiting", "taken", "acted", "void"})
# Of these the words are on record elsewhere, in the conversation of whoever took them: kept only until then.
_TO_TELL_KEPT_UNTIL_TAKEN = ("child", "asked", "host")
# Whether it is on record that what the user said in the row ``seq`` waits no more to be heard (``waits_no_more``); of the commission given.
# For good: what a task agent was handed may be in its session, whatever became of that turn, and though it is told it once more.
_WAITS_NO_MORE = (
    "EXISTS (SELECT 1 FROM events AS later, json_each(later.payload, '$.of') AS one WHERE later.commission_id = ? "
    "AND later.type = 'waits_no_more' AND later.seq > {seq} AND one.value = {seq})"
)
# Why what a commission asked to be woken for is dropped with it.
COMMISSION_OVER_REASON = "its commission is over"
# Why what the user said to a commission is said there no more: the one that goes on with it said it (``to_tell_carry``).
SAID_WITH_THE_NEXT_REASON = "said with the commission that goes on with this one"
# Why it is to be said there no more though that one is not over: another it waited with as well is, and was not told it.
OVER_WITH_ANOTHER_REASON = "another commission it was said to is over"

# Why a commission left unfinished by an earlier host process failed.
HOST_ENDED_REASON = "the host process ended before this finished"
# And as one was shut down, which it did itself.
HOST_SHUT_DOWN_REASON = "the host was shut down"

# (5: the notes sessions write to one another and what a session asked to be
# woken for have tables of their own, and a commission may rest. 7: a session
# has a preset and a card. 8: a project has members, and a leader or none.
# 9: a session has a seat, and the git worktrees task agents work in are on
# record. 10: a session's preset can be changed, and what its conversation
# was last under is on record. 11: a task agent that lasts is a row of its own,
# which its sessions belong to. 12: sessions track space brief marks and taint,
# and built-in periodic cron jobs are persisted in ``cron_jobs``. 13: the user
# may set which model one task agent is sent to; nothing of an earlier ledger
# is rewritten for it. 14: a commission has on record which preset its session
# had as it was worked on; one of an earlier ledger has none. 15: detail
# archives (full report text, persisted plan copy, diff snapshot relpath,
# media artifact metadata) live in the ``commission_archives`` side table
# without changing ``commissions`` columns. 16: channel bindings map
# (lanlan_name, channel_kind, session_key) 1:1 to a dialogue task agent
# session. 17: external channel tables (plugin bindings, channel policies,
# quarantine rejections, messages, outbox, pairing codes, memseen_state,
# share_no_entities) and ``commissions.origin_trust_tier``. 18: composable
# messenger governance, unified limit bonuses, single-use Q<id> approvals,
# remote 1A unlocks, audit, and zero-copy shared artifacts / grants. 19:
# per-channel consolidation cursors and owner inbox queue for proactive turns.
# 20: an inbound external message carries its own dispatch state on its
# ``channel_messages`` row (``nekopower.host.inbound_state``), and a budget
# reservation names the claim it was made under; earlier rows are given theirs.
# 21: a session may be asked to run in one runtime by name; nobody asked that of
# one of an earlier ledger. 22: a session has how far the user read its journal
# (``read_cursor``), and a commission may be filed by the user in the agency
# (source ``console``); nothing of an earlier ledger is rewritten for either.
# 23: a session has the account it works with in a runtime that is given some
# (``account``), and the other runtimes its task agent may have work done in
# (``partners``); one of an earlier ledger has neither. 24: the sessions the user has in
# other programs are listed (``outside_sessions``, ``nekopower.host.outside_records``), and what
# was read of them is in ``events`` under ``outside:``; nothing of an earlier ledger is rewritten. 25: what is to be said to a
# task agent is on record until it has it (``to_tell``); what was said to the commissions of an
# earlier ledger that are not over is given its rows. So is what it reported done and nobody was told
# (``commissions.reported``), and that it asked for a pull request (``worktrees.pr_asked``).
# 26: a task agent may stand at the top of the list of sessions (``agents.pinned_at``); none of an earlier ledger does.)
_SCHEMA_VERSION = 26
# The first version in which what is to be said to a task agent is on record until it has it
# (``to_tell``): what was said in a ledger of an earlier one is given its rows from ``events``.
_TO_TELL_SINCE_VERSION = 25
# The first version in which an inbound external message carries its own dispatch
# state: the messages of a ledger of an earlier one are given theirs from
# ``dispatch_pending`` and the approval records.
_INBOUND_STATE_SINCE_VERSION = 20
# The first version in which a task agent that lasts is a row of its own
# (``agents``): the sessions of a ledger of an earlier one are given theirs.
_AGENTS_SINCE_VERSION = 11
# The first version in which no session is on record as one that only reads (``seat``
# ``reads``): those of a ledger of an earlier one work in their project's directory.
_NO_READS_SINCE_VERSION = 13
# The first version in which the session of kind ``project`` is a project's
# leader, which hands work out and does none. In a ledger of an earlier one
# it was the project's one session, which did the work: those are members
# from here on (``line``). Each keeps the preset it has, the leader's
# included: what a session of it is opened as is told from the template
# that stands for it (``TaskAgentManager._template_of``), which the ledger
# cannot read, and which may be one of the user's that withholds tools.
_LEADERS_SINCE_VERSION = 8
# The first version in which a session has a preset: the sessions of a ledger
# of an earlier one are given theirs by their kind.
_PRESETS_SINCE_VERSION = 7
# The first version in which a commission is worked on in a session that is a
# row of its own; a ledger of an earlier one has its commissions given theirs.
_SESSIONS_SINCE_VERSION = 3
_BUSY_TIMEOUT_SECONDS = 5.0
# In place of the number of a wake request, where the ledger was not opened
# yet when a stop of everything asked up to which one it is to drop
# (``Ledger.notes_mark``): all that is in the file when it is opened. This
# process had written nothing by then.
AS_OPENED = -1


def _covers(stop: int, other: int) -> bool:
    """Return whether a stop up to ``stop`` drops all that one up to ``other`` drops.

    Both as they are noted next to the ledger (``Ledger.note_stop_owed``).
    ``AS_OPENED`` there is a stop that came while the file could not be
    read: it stands for all that is in the file when it is next opened,
    which is no less than any number noted before.
    """
    if stop == _ledger_facade.AS_OPENED:
        return True
    return other != _ledger_facade.AS_OPENED and stop >= other

_SCHEMA = """
CREATE TABLE IF NOT EXISTS commissions (
    id TEXT PRIMARY KEY,
    lanlan_name TEXT NOT NULL,
    title TEXT NOT NULL,
    dispatch_text TEXT NOT NULL,
    user_text TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    route TEXT,
    project TEXT,
    workdir TEXT,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    runtime TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    result_summary TEXT,
    pending_question TEXT,
    delivery TEXT,
    parent_id TEXT,
    conversation_id TEXT,
    lang TEXT,
    plugin_id TEXT,
    entry_id TEXT,
    name TEXT,
    deferred_until REAL,
    host_instance TEXT,
    session_dir TEXT,
    session_id TEXT,
    continues TEXT,
    resting_since REAL,
    chain_depth INTEGER,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    tokens_cache_read INTEGER NOT NULL DEFAULT 0,
    tokens_cache_write INTEGER NOT NULL DEFAULT 0,
    usage_allowed INTEGER,
    usage_refused INTEGER NOT NULL DEFAULT 0,
    wind_up_left INTEGER,
    ask_max_requests INTEGER,
    origin_trust_tier TEXT NOT NULL DEFAULT 'T0'
);
CREATE INDEX IF NOT EXISTS commissions_by_owner ON commissions (lanlan_name, status);
CREATE INDEX IF NOT EXISTS commissions_by_parent ON commissions (parent_id);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    lanlan_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    project TEXT,
    workdir TEXT,
    session_dir TEXT,
    runtime TEXT,
    parent_id TEXT,
    forked_from TEXT,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_active_at REAL NOT NULL,
    compacted_at REAL,
    forked_at TEXT,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    tokens_cache_read INTEGER NOT NULL DEFAULT 0,
    tokens_cache_write INTEGER NOT NULL DEFAULT 0,
    context_tokens INTEGER NOT NULL DEFAULT 0,
    preset TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    title_by TEXT NOT NULL DEFAULT '',
    duty TEXT NOT NULL DEFAULT '',
    duty_by TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    summary_by TEXT NOT NULL DEFAULT '',
    model_slot TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    model_ident TEXT NOT NULL DEFAULT '',
    model_free INTEGER NOT NULL DEFAULT 0,
    model_fallback TEXT NOT NULL DEFAULT '',
    model_tier TEXT NOT NULL DEFAULT '',
    seat TEXT NOT NULL DEFAULT '',
    preset_told TEXT NOT NULL DEFAULT '',
    model_was TEXT NOT NULL DEFAULT '',
    space_rules_mark TEXT,
    space_index_mark TEXT,
    space_tainted INTEGER NOT NULL DEFAULT 0,
    begun_anew INTEGER NOT NULL DEFAULT 0,
    agent_id TEXT,
    forked_event_rowid INTEGER,
    model_set TEXT NOT NULL DEFAULT '',
    adhoc INTEGER NOT NULL DEFAULT 0,
    wanted_runtime TEXT NOT NULL DEFAULT '',
    read_cursor INTEGER NOT NULL DEFAULT 0,
    account TEXT NOT NULL DEFAULT '',
    partners TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS sessions_by_name ON sessions (lanlan_name, name);
CREATE INDEX IF NOT EXISTS sessions_by_project ON sessions (lanlan_name, project, kind);
CREATE INDEX IF NOT EXISTS sessions_by_activity ON sessions (status, last_active_at);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    lanlan_name TEXT NOT NULL,
    name TEXT NOT NULL,
    session_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    dismissed_at REAL,
    recalled_at REAL,
    pinned_at REAL
);
CREATE INDEX IF NOT EXISTS agents_by_owner ON agents (lanlan_name);
CREATE TABLE IF NOT EXISTS agent_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    session_id TEXT,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_events_by_agent ON agent_events (agent_id, id);
CREATE TABLE IF NOT EXISTS events (
    commission_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (commission_id, seq)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    commission_id TEXT,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    sent_at REAL,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox (sent_at, next_attempt_at);
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    origin TEXT NOT NULL,
    observations INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 0,
    lanlan_name TEXT,
    source_commission TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_session TEXT NOT NULL,
    from_commission TEXT,
    to_session TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 1,
    notify_when_done INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    delivered_at REAL,
    delivered_to TEXT,
    notified_at REAL
);
CREATE INDEX IF NOT EXISTS messages_by_sender ON messages (from_session, created_at);
CREATE INDEX IF NOT EXISTS messages_by_target ON messages (to_session, status);
CREATE INDEX IF NOT EXISTS messages_by_delivery ON messages (delivered_to, notify_when_done);
CREATE TABLE IF NOT EXISTS wake_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    commission_id TEXT,
    reason TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    due_at REAL NOT NULL,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    depth INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    fired_at REAL,
    fired_into TEXT,
    taken_at REAL,
    fired_order INTEGER
);
CREATE INDEX IF NOT EXISTS wakes_pending ON wake_requests (status, due_at);
CREATE INDEX IF NOT EXISTS wakes_by_session ON wake_requests (session_id, status);
CREATE INDEX IF NOT EXISTS wakes_by_commission ON wake_requests (commission_id, status);
-- Whatever the host said it would pass on to a commission's task agent, until that one has it
-- (``ToTell``). ``id`` is both what it is known by and the order it was said in.
CREATE TABLE IF NOT EXISTS to_tell (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    commission_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    tainted INTEGER NOT NULL DEFAULT 0,
    more TEXT NOT NULL DEFAULT '{}',
    question_id TEXT,
    again_of INTEGER,
    event_seq INTEGER,
    state TEXT NOT NULL DEFAULT 'waiting',
    reason TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    created_at REAL NOT NULL,
    settled_at REAL,
    refused INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS to_tell_waiting ON to_tell (commission_id, state);
CREATE TABLE IF NOT EXISTS worktrees (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    commission_id TEXT,
    lanlan_name TEXT NOT NULL DEFAULT '',
    project TEXT,
    project_dir TEXT NOT NULL,
    repo_root TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    workdir TEXT NOT NULL,
    token TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    rounds INTEGER NOT NULL DEFAULT 0,
    checks INTEGER NOT NULL DEFAULT 0,
    conflicts TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    pr_remote TEXT NOT NULL DEFAULT '',
    pr_base_branch TEXT NOT NULL DEFAULT '',
    pr_repository TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    pr_optional INTEGER NOT NULL DEFAULT 0,
    pr_auto_repair INTEGER NOT NULL DEFAULT 0,
    pr_last_auto_repair_head TEXT NOT NULL DEFAULT '',
    pr_asked INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS worktrees_by_commission ON worktrees (commission_id);
CREATE INDEX IF NOT EXISTS worktrees_by_project ON worktrees (project, state);
CREATE TABLE IF NOT EXISTS cron_jobs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    schedule TEXT NOT NULL,
    recurring INTEGER NOT NULL DEFAULT 1,
    prompt TEXT NOT NULL,
    project TEXT,
    session_id TEXT,
    lanlan_name TEXT NOT NULL DEFAULT '',
    delivery TEXT NOT NULL DEFAULT 'passive',
    jitter_seconds REAL NOT NULL DEFAULT 0.0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL,
    next_run_at REAL,
    last_run_at REAL,
    last_commission_id TEXT,
    last_status TEXT NOT NULL DEFAULT '',
    missed_count INTEGER NOT NULL DEFAULT 0,
    catch_up INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 0,
    schedule_revision INTEGER NOT NULL DEFAULT 0,
    claim_token TEXT
);
CREATE INDEX IF NOT EXISTS cron_jobs_due ON cron_jobs (enabled, next_run_at);
CREATE INDEX IF NOT EXISTS cron_jobs_by_owner ON cron_jobs (lanlan_name, enabled);
CREATE TABLE IF NOT EXISTS commission_archives (
    commission_id TEXT PRIMARY KEY,
    full_result TEXT,
    full_result_truncated INTEGER NOT NULL DEFAULT 0,
    plan_copy TEXT,
    plan_truncated INTEGER NOT NULL DEFAULT 0,
    plan_approved_at REAL,
    diff_relpath TEXT,
    artifacts_json TEXT,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_bindings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lanlan_name TEXT NOT NULL,
    channel_kind TEXT NOT NULL,
    session_key TEXT NOT NULL,
    session_id TEXT NOT NULL,
    runtime_set TEXT NOT NULL DEFAULT 'builtin',
    memory_policy_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (lanlan_name, channel_kind, session_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS channel_bindings_by_session ON channel_bindings (session_id);
CREATE TABLE IF NOT EXISTS channel_consolidation_cursors (
    channel_slug TEXT PRIMARY KEY,
    lanlan_name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    external_chat_id TEXT NOT NULL DEFAULT '',
    chat_type TEXT NOT NULL DEFAULT 'group',
    last_message_id INTEGER NOT NULL DEFAULT 0,
    memo_message_id INTEGER NOT NULL DEFAULT 0,
    extracted_message_id INTEGER NOT NULL DEFAULT 0,
    pending_memo_key TEXT NOT NULL DEFAULT '',
    pending_memo_text TEXT NOT NULL DEFAULT '',
    last_consolidated_at REAL NOT NULL DEFAULT 0.0,
    last_attempt_at REAL NOT NULL DEFAULT 0.0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS channel_consolidation_due ON channel_consolidation_cursors (last_consolidated_at);
CREATE TABLE IF NOT EXISTS owner_inbox_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lanlan_name TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'channel_consolidation',
    source_channel TEXT NOT NULL DEFAULT '',
    source_label TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    view_count INTEGER NOT NULL DEFAULT 0,
    max_views INTEGER NOT NULL DEFAULT 3,
    delivered_at REAL,
    acked_at REAL,
    dedup_hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS owner_inbox_pending ON owner_inbox_messages (lanlan_name, acked_at, expires_at, id);
"""


@dataclass(frozen=True, slots=True)
class Commission:
    """One row of ``commissions``."""

    id: str
    # Legacy name for the character name. It is the column name in every ledger table
    # (keyword arguments go straight to columns), so it stays here and in the host API.
    lanlan_name: str
    title: str
    # The sentence she dispatched, and the user's own words.
    dispatch_text: str
    user_text: str
    # "dispatch": she called the tool. "promised": filed for her after she
    # agreed out loud. "task_agent": started by another task agent.
    source: str
    # "plugin" or "task_agent"; None until the second round has decided.
    route: str | None
    project: str | None
    workdir: str | None
    status: str
    status_reason: str
    runtime: str | None
    created_at: float
    updated_at: float
    started_at: float | None
    ended_at: float | None
    result_summary: str | None
    # JSON text of what the user is being asked, while ``waiting_user``.
    pending_question: str | None
    # The delivery mode set for this commission; None leaves it to the report.
    delivery: str | None
    parent_id: str | None
    conversation_id: str | None
    lang: str | None
    # The entry a direct call goes to.
    plugin_id: str | None
    entry_id: str | None
    # How a parent task agent addresses this one.
    name: str | None
    # Until when a deferred plugin result may still arrive.
    deferred_until: float | None
    host_instance: str | None
    # Where its task agent's session (the conversation so far) is kept, as
    # ``workdir`` says where it works: written when it is first taken up.
    # The data root may be moved later; the ledger goes along and the
    # sessions stay, so the place is on record and not worked out anew.
    session_dir: str | None = None
    # The session a task agent works on it in (``sessions.id``); None until it
    # is handed to a task agent. Several commissions can name one session.
    session_id: str | None = None
    # The commission this one follows up: one that was done or stopped, and
    # is gone on with as a commission of its own in the same session.
    continues: str | None = None
    # How it was filed when it was given its session (``orchestrator.py``):
    # ``new`` for one that belongs with nothing that was there, ``follow_up``
    # for one that changes or asks about what was made, ``recurrence`` for
    # the same job once more. None for one that was not looked at so (a task
    # agent's own, one filed in a copy).
    relation: str | None = None
    # The session of the leader that handed it over to the member it is
    # worked on in; None for one that was not handed over.
    handed_by: str | None = None
    # The session of the leader its project had when it went to a member
    # directly, without the leader handing it over (it plainly went on
    # with that member's work): the leader is told what came of it, as of
    # one it handed over. None otherwise.
    beside_leader: str | None = None
    # Since when it rests: ``working``, with nobody at work on it, until
    # something it asked to be woken for comes (``Ledger.rest``). No runtime
    # has its session open meanwhile, and it does not hold its session. None
    # for one that does not rest; any change of its status ends the rest.
    resting_since: float | None = None
    # How far it is from what the user asked for, counted in sessions that
    # wrote to one another: None (0) for one she dispatched, and for one
    # filed for a note, the depth that note had. A note it writes is one
    # deeper, and one that would be too deep is refused.
    chain_depth: int | None = None
    # What the model requests made for it used so far, those of the task
    # agents it started included (``Ledger.add_usage``): how many requests,
    # and their tokens as the provider counted them. ``tokens_in`` is the
    # input that was not read from a cache.
    requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cache_read: int = 0
    tokens_cache_write: int = 0
    # Up to how many tokens it may use before the user is asked whether it
    # is to go on; None for the setting (``TASK_AGENT_USAGE_LIMIT_TOKENS``).
    # Raised when the user allows more.
    usage_allowed: int | None = None
    # Non-zero on the root commission once the user refuses extra usage for
    # the current round; preserved while resting (including across host
    # restarts) and cleared when the round ends or a new round starts.
    usage_refused: int = 0
    # Remaining wrap-up model requests after usage was refused for the
    # current round; None when not winding up, 0 when wrap-up is exhausted.
    # Preserved while resting (including across host restarts) and cleared
    # when the round ends, a new round starts, or extra usage is allowed.
    wind_up_left: int | None = None
    # Effective request ceiling persisted when a cross-session ``ask`` fork
    # commission is filed (governed ``dialogue_ask_max_requests`` or
    # ``session_ask_max_requests``); None for non-ask commissions or rows
    # created before this column existed.
    ask_max_requests: int | None = None
    # The preset its session had when somebody last began to work on it: what it was
    # done as counts by this (``growth.py``). Written with the move to ``working``,
    # and by nothing else. None for one nobody worked on, and for one of a ledger
    # from before this was written.
    preset: str | None = None
    # Origin trust tier for privilege and taint boundaries: ``T0`` (local desktop),
    # ``T1`` (owner-bound external DM), or ``T2`` (external group / non-owner DM).
    origin_trust_tier: str = "T0"
    # Explicit one-task choice, written at filing and kept when the task resumes.
    pr_delivery_requested: int = 0
    pr_auto_allowed: int = 0
    # What its task agent reported done while more was to be said to it, and nobody was told yet (JSON,
    # ``nekopower.runtime.reported``): told with how it ends, in whichever session, and by whichever host process.
    reported: str = ""

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def resting(self) -> bool:
        return self.status == "working" and self.resting_since is not None

    @property
    def tokens(self) -> int:
        """Return the tokens it used: what every request sent and got back, read from a cache or not."""
        return self.tokens_in + self.tokens_out + self.tokens_cache_read + self.tokens_cache_write

    def question(self) -> dict[str, Any] | None:
        """Return the pending question as a dict, or None."""
        if not self.pending_question:
            return None
        try:
            value = json.loads(self.pending_question)
        except (ValueError, RecursionError):
            return None
        return value if isinstance(value, dict) else None


_COMMISSION_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(Commission))
# Columns of ``commissions`` that the first schema did not have, with their
# types: added to a ledger that was made before them when it is opened. Its
# rows read as NULL there.
_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("session_dir", "TEXT"),
    ("session_id", "TEXT"),
    ("continues", "TEXT"),
    ("resting_since", "REAL"),
    ("chain_depth", "INTEGER"),
    ("requests", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_in", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_out", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_cache_read", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_cache_write", "INTEGER NOT NULL DEFAULT 0"),
    ("usage_allowed", "INTEGER"),
    ("usage_refused", "INTEGER NOT NULL DEFAULT 0"),
    ("wind_up_left", "INTEGER"),
    ("ask_max_requests", "INTEGER"),
    ("relation", "TEXT"),
    ("handed_by", "TEXT"),
    ("beside_leader", "TEXT"),
    ("preset", "TEXT"),
    ("origin_trust_tier", "TEXT NOT NULL DEFAULT 'T0'"),
    ("pr_delivery_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("pr_auto_allowed", "INTEGER NOT NULL DEFAULT 0"),
    ("reported", "TEXT NOT NULL DEFAULT ''"),
)
# What is counted of the model requests, with a commission and with a session.
_USAGE_COLUMNS: tuple[str, ...] = ("requests", "tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write")
# Valid origin trust tiers ordered from highest trust (0) to lowest trust / highest risk (2).
_TRUST_TIER_RANK: dict[str, int] = {"T0": 0, "T1": 1, "T2": 2}
# Columns ``update`` may write. The status is not among them, nor is whether
# the commission rests, which is written where it is decided (``rest``), nor
# what was used (``add_usage``) and what may be (``allow_usage``), nor the
# immutable ``origin_trust_tier``.
_UPDATABLE: frozenset[str] = (
    frozenset(_COMMISSION_COLUMNS)
    - {
        "id",
        "status",
        "created_at",
        "host_instance",
        "resting_since",
        "usage_allowed",
        "usage_refused",
        "wind_up_left",
        "ask_max_requests",
        "preset",
        "origin_trust_tier",
        "pr_delivery_requested",
        "pr_auto_allowed",
    }
    - frozenset(_USAGE_COLUMNS)
)


@dataclass(frozen=True, slots=True)
class Session:
    """One row of ``sessions``: a task agent's conversation, which outlasts the commissions worked on in it.

    What was said is kept in ``session_dir`` by the runtime that holds it
    (``runtime``), and the task agent works in ``workdir``; they are set
    when the session is first opened. ``status`` says where the session
    stands (``SESSION_STATUSES``): ``running`` while a commission is worked
    on in it, ``waiting`` while one waits for the user, ``idle`` while it
    is open in a runtime with no run under way, ``closed`` when no runtime
    has it open (what was said is kept, and it can be gone on with),
    ``cleared`` once what was said was removed, being old. ``compacting``
    while the host has it summed up with no commission at work in it
    (``TaskAgentManager``): it is closed again when that is done, or cut
    short by a commission that is to be worked on in it.
    """

    id: str
    # How it is addressed; no two sessions of one character share a name.
    name: str
    lanlan_name: str
    kind: str
    project: str | None
    workdir: str | None
    session_dir: str | None
    runtime: str | None
    # The session of the task agent that started this one's.
    parent_id: str | None
    # The session this one was made from by copying what was said in it
    # (``kind`` ``"fork"``), and the entry of that one's record the copy
    # ends with (``forked_at``, further down).
    forked_from: str | None
    status: str
    created_at: float
    # When a commission of it last changed its status.
    last_active_at: float
    compacted_at: float | None
    forked_at: str | None = None
    # What the model requests made in it used so far, as with a commission.
    requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cache_read: int = 0
    tokens_cache_write: int = 0
    # How long its conversation was as of its last request, with what every
    # request begins with: what the next one sends, about.
    context_tokens: int = 0
    # Which preset it has (``templates.py``): what it may do and what it is
    # told of its role. Set when the session is made, by its kind unless one
    # is named (``PRESET_OF_KIND``), and changed by ``Ledger.change_preset``
    # alone, for a member of a project or a session of one commission.
    preset: str = ""
    # Its card, for whoever shows the sessions: a short title (empty until
    # somebody writes one; the name of the preset is shown meanwhile), what
    # kind of work it takes, and what it has done so far. Each with who
    # wrote it (``CARD_AUTHORS``; empty while the line is). Written by
    # ``Ledger.write_card`` only: what the user wrote stays the user's, and
    # what the session said it takes is not written over by a review.
    title: str = ""
    title_by: str = ""
    duty: str = ""
    duty_by: str = ""
    summary: str = ""
    summary_by: str = ""
    # The model its task agent is sent to (``role_models.py``), settled when
    # it is made and kept for as long as it lasts: a model chosen anew
    # midway would lose what the provider cached of the conversation.
    # ``model_slot`` is the slot of the model panel it goes by, "" for the
    # task agent model of the main app; ``model_name`` the model's name;
    # ``model_ident`` stands for its address and name (a digest: neither is
    # kept), "" while nothing is settled; ``model_free`` whether what is
    # sent goes with the built-in free key; ``model_fallback`` why the
    # preset's setting could not be used and its default was ("" when it
    # could); ``model_tier`` the tier of the main app it follows ("" for a
    # slot the user filled in), the one it may follow to another provider.
    # Never an address or a key.
    model_slot: str = ""
    model_name: str = ""
    model_ident: str = ""
    model_free: int = 0
    model_fallback: str = ""
    model_tier: str = ""
    # Where it works, beyond what ``workdir`` says (``SEATS``): "" for
    # wherever that is; ``tree`` for one that changes files beside others of
    # its project, in a git worktree made for each commission where one can
    # be made (``TaskAgentManager``; ``workdir`` is the last one's then, or
    # the project's directory where none could be made); ``own`` for one
    # that was a session of its own before it became a project's, whose
    # directory stays where it is when the project is given another.
    seat: str = ""
    # The preset its task agent last knew itself as: what it was first
    # started under, and after a change the one it was told of. Written by
    # starts alone, with what the start opened it as, once its task agent
    # has it (``Ledger.preset_was_told``): where it is not the preset the
    # session has, the next start tells the task agent of the change
    # (``TaskAgentManager._start``). What the head of its requests was put
    # together for is kept with that head, by the runtime
    # (``SystemSnapshot.head_of``): a start may renew the head and end
    # before its task agent took a word. "" for a session that was never
    # started (and one last started by a build that did not keep it).
    preset_told: str = ""
    # Where its task agent last ran (a ``model_ident``), while its row says it
    # is sent elsewhere by something other than a start: a change of its
    # preset writes the model of the preset it is given, which it has not run
    # on yet (``Ledger.change_preset``). The next start, which sends it
    # there, takes this away (``Ledger.model_ran``). Nothing of its
    # conversation goes to the model on its row before that
    # (``TaskAgentManager._idle_model``): not by the preset it was told of
    # alone, which a change and a change back leave as it was. "" otherwise.
    model_was: str = ""
    # Content marks of the space rules and indexes when this session last
    # refreshed its brief (None until first recorded).
    space_rules_mark: str | None = None
    space_index_mark: str | None = None
    # Non-zero once this session's transcript has received untrusted external
    # input (e.g. web search/fetch or cross-session notes); cleared when the
    # session history is cleared.
    space_tainted: int = 0
    # How often a runtime could not take up what was said in it, and began it anew: which time it was is on
    # record with each commission opened in it (``opened``), and what it took before is not there any more.
    begun_anew: int = 0
    # The task agent it is a session of (``Agent``), for the kinds that are one's own
    # (``AGENT_KINDS``); None for a task agent another one started, and for a copy.
    agent_id: str | None = None
    # Exact ledger ``events.rowid`` watermark recorded when this fork session was
    # created so pre-fork lineage taint checks do not rely on equal timestamps.
    forked_event_rowid: int | None = None
    # The slot of the model panel the user set this one task agent to be sent to
    # (``Ledger.set_model``); "" for one that goes by its preset. While it is
    # set, a change of its preset leaves the model it is sent to alone, and it
    # goes along into a session its task agent is recalled into. Kept as the
    # user set it also where that slot cannot be used any more and the
    # preset's default is (``model_fallback`` says why): the user takes it away.
    model_set: str = ""
    # Non-zero for an ad-hoc project member opened via the staff ``open`` tool:
    # shelved as idle after ``SESSION_ADHOC_MEMBER_LIFETIME_HOURS`` instead of
    # ``SESSION_SINGLE_LIFETIME_DAYS`` so it releases its project slot sooner.
    # Cleared when explicitly recalled by the user.
    adhoc: int = 0
    # The runtime this session was asked to run in by name, by whoever made it;
    # "" where nobody named one. Not ``runtime``, which is where it was opened
    # last: once something was said there it stays there, whatever this says.
    wanted_runtime: str = ""
    # How far the user read the session's journal: the ``rowid`` of the latest row of
    # ``events`` an entry they saw is as new as. 0 for nothing read.
    read_cursor: int = 0
    # The account it works with where its runtime is given some, by its id: the one it was
    # opened with, or before that the one whoever made it named. "" where nobody named one
    # and it was not opened yet, and for a runtime that is given none.
    account: str = ""
    # The other runtimes its task agent may have work done in, as JSON (``partners.py``).
    partners: str = ""

    @property
    def tokens(self) -> int:
        """Return the tokens it used: what every request sent and got back, read from a cache or not."""
        return self.tokens_in + self.tokens_out + self.tokens_cache_read + self.tokens_cache_write


@dataclass(frozen=True, slots=True)
class Agent:
    """One row of ``agents``: a task agent that lasts, whatever becomes of the sessions it works in.

    Its card, its preset and the model it is sent to are those of the
    session it works in now (``session_id``): it has one at a time. A
    session it worked in before (it was recalled into another) stays
    on record with what was worked on in it, and takes no more work.
    """

    id: str
    lanlan_name: str
    # What it is called, wherever it works: the name of its first session.
    name: str
    session_id: str
    created_at: float
    # When the user dismissed it; None for one that was not, or was recalled since.
    dismissed_at: float | None = None
    # When the user last recalled it: it counts as in use since then.
    recalled_at: float | None = None
    # Since when the user wants it at the top of the list of sessions, in whichever it works; None for one they do not.
    pinned_at: float | None = None

    def shelved(self, session: Session, now: float, lifetime: float) -> str:
        """Return how it stands as the task agent of ``session`` with nothing under way there (``SHELVED``).

        ``dismissed`` also for a session it works in no longer: nothing
        is given to that one. A leader is dismissed like any, and is
        never ``idle``.
        """
        if session.kind not in AGENT_KINDS:
            return ""
        if self.session_id != session.id or self.dismissed_at is not None:
            return "dismissed"
        if session.kind not in SHELVED_KINDS:
            return ""
        effective = lifetime if math.isinf(lifetime) else _ledger_facade.session_idle_lifetime(session, lifetime)
        return "idle" if now - max(session.last_active_at, self.recalled_at or 0.0) >= effective else ""


def session_idle_lifetime(session: Session, default_lifetime: float | None = None) -> float:
    """Return the idle-shelving lifetime in seconds for ``session``.

    Ad-hoc project members opened via the staff ``open`` tool (``session.adhoc``)
    use ``SESSION_ADHOC_MEMBER_LIFETIME_HOURS`` (capped by ``default_lifetime``
    when a shorter explicit finite bound is supplied); all other shelvable
    sessions use ``SESSION_SINGLE_LIFETIME_DAYS``. An infinite
    ``default_lifetime`` is preserved verbatim (used when work is under way).
    """
    if default_lifetime is not None and math.isinf(default_lifetime):
        return float(default_lifetime)
    from config import nekopower_settings as settings

    base = (
        float(default_lifetime)
        if default_lifetime is not None
        else float(settings.SESSION_SINGLE_LIFETIME_DAYS) * 86400.0
    )
    if session.kind == "line" and session.adhoc:
        adhoc_seconds = max(0.0, float(settings.SESSION_ADHOC_MEMBER_LIFETIME_HOURS) * 3600.0)
        return min(base, adhoc_seconds)
    return base


_AGENT_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(Agent))


# (``reads``: a member a leader made as one that only reads, in a build that asked the
# user about a new member only where it could change files. None is made so by now: every
# new member is asked about as it is made, and the rows of a ledger of that build are
# changed to "" as it is opened, ``_NO_READS_SINCE_VERSION``.)
SEATS: tuple[str, ...] = ("", "tree", "own", "reads")
_SESSION_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(Session))
# Whether a session (``s``) is the one its task agent (``a``, its row of ``agents``) works in
# and was not dismissed from. (One with no task agent on record counts: none of a kind that
# has one is without, in a ledger of this build.)
_IN_POST = "(a.id IS NULL OR (a.session_id = s.id AND a.dismissed_at IS NULL))"
# The leader a project has for one character: the session of that kind its task agent works
# in and was not dismissed from. One the user dismissed leads nothing until it is recalled,
# and the project is one without a leader meanwhile.
_LEADER_OF = (
    "SELECT s.* FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
    f"WHERE s.lanlan_name = ? AND s.project = ? AND s.kind = 'project' AND {_IN_POST} "
)
# Columns of ``sessions`` that its first schema did not have; see ``_ADDED_COLUMNS``.
_ADDED_SESSION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("forked_at", "TEXT"),
    ("requests", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_in", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_out", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_cache_read", "INTEGER NOT NULL DEFAULT 0"),
    ("tokens_cache_write", "INTEGER NOT NULL DEFAULT 0"),
    ("context_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("preset", "TEXT NOT NULL DEFAULT ''"),
    ("title", "TEXT NOT NULL DEFAULT ''"),
    ("title_by", "TEXT NOT NULL DEFAULT ''"),
    ("duty", "TEXT NOT NULL DEFAULT ''"),
    ("duty_by", "TEXT NOT NULL DEFAULT ''"),
    ("summary", "TEXT NOT NULL DEFAULT ''"),
    ("summary_by", "TEXT NOT NULL DEFAULT ''"),
    ("model_slot", "TEXT NOT NULL DEFAULT ''"),
    ("model_name", "TEXT NOT NULL DEFAULT ''"),
    ("model_ident", "TEXT NOT NULL DEFAULT ''"),
    ("model_free", "INTEGER NOT NULL DEFAULT 0"),
    ("model_fallback", "TEXT NOT NULL DEFAULT ''"),
    ("model_tier", "TEXT NOT NULL DEFAULT ''"),
    ("seat", "TEXT NOT NULL DEFAULT ''"),
    ("preset_told", "TEXT NOT NULL DEFAULT ''"),
    ("model_was", "TEXT NOT NULL DEFAULT ''"),
    ("space_rules_mark", "TEXT"),
    ("space_index_mark", "TEXT"),
    ("space_tainted", "INTEGER NOT NULL DEFAULT 0"),
    ("begun_anew", "INTEGER NOT NULL DEFAULT 0"),
    ("agent_id", "TEXT"),
    ("forked_event_rowid", "INTEGER"),
    ("model_set", "TEXT NOT NULL DEFAULT ''"),
    ("adhoc", "INTEGER NOT NULL DEFAULT 0"),
    ("wanted_runtime", "TEXT NOT NULL DEFAULT ''"),
    ("read_cursor", "INTEGER NOT NULL DEFAULT 0"),
    ("account", "TEXT NOT NULL DEFAULT ''"),
    ("partners", "TEXT NOT NULL DEFAULT ''"),
)
# The columns that say which model a session's task agent is sent to, other than whether it goes free.
_MODEL_TEXT_COLUMNS: tuple[str, ...] = ("model_slot", "model_name", "model_ident", "model_fallback", "model_tier")
# The columns of a session's card: its lines, and who wrote each.
_CARD_COLUMNS: frozenset[str] = frozenset(CARD_FIELDS) | {f"{name}_by" for name in CARD_FIELDS}
# Columns ``update_session`` may write. What was used is written by
# ``add_usage``, and where a copy was made from when it is made. A session's
# preset is written by ``change_preset``, with what goes on record of the
# change (what its conversation was last under by ``preset_was_told`` as
# well); its card by ``write_card``, which keeps what the user wrote.
_SESSION_UPDATABLE: frozenset[str] = (
    frozenset(_SESSION_COLUMNS)
    - {
        "id", "lanlan_name", "kind", "created_at", "forked_from", "forked_at", "forked_event_rowid",
        "context_tokens", "preset", "preset_told", "model_was", "agent_id", "model_set", "adhoc",
    }
    - frozenset(_USAGE_COLUMNS)
    - _CARD_COLUMNS
)
# What whoever makes a session may say of it (``create_session``, ``project_session``): any
# column but which task agent it is a session of. One of a kind that has one is made with
# its own, and only a recall gives a task agent a session more (``recall_agent``). Nor
# which model the user set it to: that is set of one that is there (``set_model``).
_SESSION_GIVEN: frozenset[str] = frozenset(_SESSION_COLUMNS) - {"agent_id", "model_set", "begun_anew"}
# How long the name of a preset may be: that of a template (``templates.py``).
_PRESET_NAME_MAX = 64


class SeatChanged(ValueError):
    """A git worktree is not put on record: the session it was to be made for has another seat by now."""


def _card_author(name: str, by: Any) -> str:
    """Return who wrote a line of a card, as it is given; raises for one that cannot have written that line."""
    if by not in CARD_AUTHORS:
        raise ValueError(f"unknown author of a card line {by!r}")
    if by == "self" and name not in CARD_SELF_WRITTEN:
        raise ValueError(f"a session does not write the {name} of its card itself")
    return str(by)


def _author_of_nothing(by: str) -> str:
    """Return who is put down as the author of a line that is empty.

    Nobody, as a rule: an empty line was not written. But a line the user
    emptied is the user's all the same: it was their decision that it
    says nothing, and a review does not fill it in again.
    """
    return "user" if by == "user" else ""


def _card_line(name: str, value: Any) -> str:
    """Return a line of a card as it is kept: on one line, within the cap of that line."""
    from config import nekopower_settings as settings
    from utils.tokenize import truncate_to_tokens

    caps = {
        "title": settings.CARD_TITLE_MAX_TOKENS,
        "duty": settings.CARD_DUTY_MAX_TOKENS,
        "summary": settings.CARD_SUMMARY_MAX_TOKENS,
    }
    return truncate_to_tokens(" ".join(str(value or "").split()), caps[name])


@dataclass(frozen=True, slots=True)
class UsageStanding:
    """How much a commission's work has used, and how much it may.

    Of the commission no task agent started (``root``): what the task
    agents it started use is its own, and it is the one the user allows
    more for. ``refused`` records whether the user refused extra usage on
    ``root`` during the current round; ``wind_up_left`` records how many
    wrap-up requests the queried commission still has left (None if it has
    not been told to wind up yet).
    """

    root: str
    used: int
    # None: nothing was allowed beyond the setting yet.
    allowed: int | None
    refused: bool = False
    wind_up_left: int | None = None


@dataclass(frozen=True, slots=True)
class Transition:
    """Result of asking for a status change."""

    applied: bool
    commission: Commission | None
    previous: str | None
    # Why it was refused; empty when applied.
    refusal: str = ""
    # Outbox rows stored together with an accepted move.
    outbox_ids: tuple[int, ...] = ()
    # With a move to ``done`` that brought its task agent to a level: ``{"agent_id",
    # "session_id", "name", "preset", "title", "lang", "level", "was", "done", "commission"}``. None otherwise.
    level_up: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class LedgerEvent:
    commission_id: str
    seq: int
    ts: float
    type: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CommissionArchive:
    """One row of ``commission_archives``: unbounded-summary detail kept apart from ``commissions``."""

    commission_id: str
    full_result: str | None = None
    full_result_truncated: bool = False
    plan_copy: str | None = None
    plan_truncated: bool = False
    plan_approved_at: float | None = None
    diff_relpath: str | None = None
    artifacts: tuple[dict[str, Any], ...] = ()
    updated_at: float = 0.0


@dataclass(frozen=True, slots=True)
class OutboxItem:
    id: int
    commission_id: str | None
    kind: str
    payload: dict[str, Any]
    created_at: float
    attempts: int
    next_attempt_at: float
    sent_at: float | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class Message:
    """One row of ``messages``: what a session wrote to another, or what the host tells a session of one.

    ``queued`` until it is handed to the session it is for, ``delivered``
    from then on, ``void`` when it never will be. ``delivered_to`` is the
    commission that was at work in that session, or was filed for it, when
    it was handed over. A note whose sender asked to be told
    (``notify_when_done``) is answered for once: ``notified_at`` says when
    the sender was told that the turn it began is over, or that it waited
    in vain, or that nobody waits for word of it any more.
    """

    id: int
    from_session: str
    from_commission: str | None
    to_session: str
    kind: str
    body: str
    body_hash: str
    # Of a note: one more than the depth of the commission that wrote it.
    depth: int
    notify_when_done: bool
    status: str
    status_reason: str
    created_at: float
    delivered_at: float | None
    delivered_to: str | None
    notified_at: float | None


@dataclass(frozen=True, slots=True)
class WakeRequest:
    """One row of ``wake_requests``: a session is to be given something, at a time.

    ``commission_id`` names the commission that asked for it (a time it
    set, word of a note it sent): it is that commission's, handed to it
    alone and dropped when it is over. A request without one is for the
    session, whatever it is at then: a note another session wrote.

    ``fired`` says that it was handed to a commission (``fired_into``);
    ``taken_at`` says when that commission's session was seen to have it
    in its conversation. Between the two it is on its way: a session that
    closes before taking it has it put back, and what a process leaves
    like that when it ends is handed over again by the next.
    """

    id: int
    session_id: str
    commission_id: str | None
    reason: str
    note: str
    message_id: int | None
    due_at: float
    status: str
    status_reason: str
    depth: int
    created_at: float
    fired_at: float | None
    fired_into: str | None
    taken_at: float | None


@dataclass(frozen=True, slots=True)
class ToTell:
    """One thing the host said it would pass on to a commission's task agent (``to_tell``).

    A row from before anyone is told that it will be passed on, and
    ``waiting`` until the task agent has it. Which session it is on its way
    to is not on record: that ends with the process, and it is then said
    anew to whichever session goes on with the commission.
    """

    id: int
    commission_id: str
    kind: str
    # As it is sent. None only of an ``answer`` whose question (``question_id``) nobody answered yet:
    # that has its place among what is said from when it was asked.
    text: str | None
    # It brings what was read outside.
    tainted: bool
    # What only some kinds need, by name.
    more: dict[str, Any]
    question_id: str | None
    # The row this says once more, in another session than the one that has it.
    again_of: int | None
    # The event of the commission that shows it on a page, where one does.
    event_seq: int | None
    state: str
    reason: str
    # The session that has it.
    session_id: str | None
    created_at: float
    settled_at: float | None
    # How often a runtime turned it away, in whichever session.
    refused: int


@dataclass(frozen=True, slots=True)
class SaidTo:
    """What the user said to one commission, for one that goes on with it (``Ledger.said_along``)."""

    commission: Commission
    # The entry of the journal that shows what it was given (``<commission>:<seq>``, as the journal names
    # them); and the one of an earlier commission that this says once more, for a page's "try again" ("" for none).
    entry: str
    again: str
    # A session took its opening message; and the one that the commission going on is worked on in did, or the one that is a
    # copy of, and has it yet: what was said to this one is in that conversation.
    opened: bool
    is_there: bool
    # All they said to it since, whatever became of that, in the order it was said.
    rows: tuple[ToTell, ...]
    # When it was filed, and when each of those was said (None: no event shows that yet), among all that was said to any
    # commission: the numbers of the events (``rowid``), not a clock's.
    filed_at: int = 0
    said_at: tuple[int | None, ...] = ()
    # Of one that ``is_there``, by the same numbers: when that conversation last took its opening message; and, of what
    # was said to it, up to when that is there (None: all): a copy has it as it was made.
    opened_at: int | None = None
    there_upto: int | None = None
    # Which of ``rows`` were said by another that went on with this one, in a conversation that is not that one; and which
    # were by one of which it is not on record whether that conversation has it.
    elsewhere: frozenset[int] = frozenset()
    maybe_elsewhere: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class Resting:
    """What ``Ledger.rest`` wrote: until when the commission rests, and since when."""

    until: float
    since: float


@dataclass(frozen=True, slots=True)
class MessageLimits:
    """How much one session may write to others; see ``Ledger.message_add``."""

    # Seconds between two notes of one session to the same other one.
    target_interval: float
    # Notes one session may write within an hour.
    per_hour: int
    # Notes that may wait for one session at a time.
    queue_max: int
    # Within so many seconds the same words to the same session are sent once.
    dedup_seconds: float


@dataclass(frozen=True, slots=True)
class SessionRow:
    """A session with the commissions last worked on in it, the newest first; see ``Ledger.find_sessions``."""

    session: Session
    commissions: tuple[Commission, ...]


@dataclass(frozen=True, slots=True)
class ChannelBinding:
    """One 1:1 binding from ``(lanlan_name, channel_kind, session_key)`` to a dialogue session."""

    id: int
    lanlan_name: str
    channel_kind: str
    session_key: str
    session_id: str
    runtime_set: str
    memory_policy_json: str
    created_at: float
    updated_at: float

    def memory_policy(self) -> dict[str, Any]:
        """Return the parsed memory policy dictionary for this binding."""
        raw = _load(self.memory_policy_json)
        return raw if isinstance(raw, dict) else {}


_CHANNEL_BINDING_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(ChannelBinding))


@dataclass(frozen=True, slots=True)
class BoardRows:
    """What the board of sessions is put together from, read in one go; see ``Ledger.board_rows``."""

    # The sessions on the board: those of projects, then those of one
    # commission, then the task agents and the copies of both.
    sessions: tuple[Session, ...]
    # By session: the commission in hand there, if one is under way.
    in_hand: dict[str, Commission]
    # By commission in hand: what its latest tool calls were given
    # (``tool_start`` events), the newest first.
    tool_calls: dict[str, tuple[dict[str, Any], ...]]
    # By project: how many of its commissions were done since the day began.
    done_today: dict[str, int]
    # How many rows this ledger had written when these were read (``changes``).
    changes: int
    # By id: the task agents the sessions on the board are sessions of (``Session.agent_id``).
    agents: dict[str, Agent] = field(default_factory=dict)
    # By id of those: how many commissions each has done, as its level counts them (``growth.py``).
    done: dict[str, int] = field(default_factory=dict)
    # Active 1:1 channel bindings for dialogue sessions (empty when none or filtered by project).
    channel_bindings: tuple[ChannelBinding, ...] = ()
    # Dialogue sessions referenced by ``channel_bindings``.
    channel_sessions: tuple[Session, ...] = ()


@dataclass(frozen=True, slots=True)
class ShelvedRow:
    """A task agent that takes no work, with the session it last worked in; see ``Ledger.library``."""

    agent: Agent
    session: Session
    # ``dismissed`` or ``idle`` (``SHELVED``).
    shelved: str
    # Since when it is shelved: when it was dismissed, or when it had been out of use for the
    # lifetime (since its last commission was over, or since it was last recalled).
    since: float
    # How many commissions of hers it has done, in all its sessions.
    done: int
    # How many of them its level counts (``growth.py``).
    counted: int = 0


# Told about a commission that was filed (``previous`` None) or whose status
# changed (``previous`` is the status it had).
Listener = Callable[[Commission, "str | None"], None]
# Given the kind and payload of a report stored with a move to ``done``, and what level that
# move brought the commission's task agent to (``Transition.level_up``), returns the payload
# to store. Runs on the ledger thread.
LevelTold = Callable[[str, "dict[str, Any]", "dict[str, Any]"], "dict[str, Any]"]
# Given a commission that reconciling failed, returns the ``(kind, payload)``
# outbox row that reports it, or None. Runs on the ledger thread.
ReconcileReport = Callable[[Commission], "tuple[str, dict[str, Any]] | None"]


def new_commission_id() -> str:
    """Return a new commission id. It doubles as the task agent's session id."""
    return uuid.uuid4().hex


def new_session_id() -> str:
    """Return a new session id."""
    return uuid.uuid4().hex


def new_cron_job_id() -> str:
    """Return a new cron job id."""
    return uuid.uuid4().hex[:16]


@dataclass(frozen=True, slots=True)
class CronJob:
    """One row of ``cron_jobs``: a built-in periodic or one-shot scheduled task."""

    id: str
    name: str
    schedule: str
    recurring: bool
    prompt: str
    project: str | None
    session_id: str | None
    lanlan_name: str
    delivery: str
    jitter_seconds: float
    enabled: bool
    created_at: float
    updated_at: float
    expires_at: float | None = None
    next_run_at: float | None = None
    last_run_at: float | None = None
    last_commission_id: str | None = None
    last_status: str = ""
    missed_count: int = 0
    catch_up: bool = True
    revision: int = 0
    schedule_revision: int = 0
    claim_token: str | None = None

    def to_json(self) -> dict[str, Any]:
        """Return it as a console API object."""
        return {
            "id": self.id,
            "name": self.name,
            "schedule": self.schedule,
            "recurring": self.recurring,
            "prompt": self.prompt,
            "project": self.project,
            "session_id": self.session_id,
            "lanlan_name": self.lanlan_name,
            "delivery": self.delivery,
            "jitter_seconds": self.jitter_seconds,
            "enabled": self.enabled,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "last_commission_id": self.last_commission_id,
            "last_status": self.last_status,
            "missed_count": self.missed_count,
            "catch_up": self.catch_up,
        }


_CRON_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(CronJob))
_CRON_UPDATABLE: frozenset[str] = frozenset(
    {
        "name",
        "schedule",
        "recurring",
        "prompt",
        "project",
        "session_id",
        "lanlan_name",
        "delivery",
        "jitter_seconds",
        "enabled",
        "expires_at",
        "next_run_at",
        "last_run_at",
        "last_commission_id",
        "last_status",
        "missed_count",
        "catch_up",
    }
)


_CRON_SCHEDULE_FIELDS: frozenset[str] = frozenset(
    {"schedule", "recurring", "enabled", "next_run_at"}
)


class CronRevisionConflict(RuntimeError):
    """Raised by ``Ledger.cron_update`` when ``expected_revision`` no longer matches."""


def _scan_json_string(text: str, start: int) -> tuple[str | None, int]:
    """Read a JSON double-quoted string starting at ``start``; return ``(decoded, next_idx)``."""
    n = len(text)
    if start >= n or text[start] != '"':
        return None, n
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            try:
                val = json.loads(text[start : i + 1])
            except (TypeError, ValueError):
                return None, i + 1
            return (val if isinstance(val, str) else None), i + 1
        i += 1
    return None, n


def _extract_top_level_json_name(raw_str: str, *, allow_input: bool = True) -> str | None:
    """Extract a top-level ``"name"`` string field from a possibly truncated JSON object.

    Only inspects keys at depth 1 (plus one optional DSH ``"input"`` wrapper when
    ``allow_input`` is True) so nested fields such as ``arguments.name`` can never
    masquerade as the capability target when truncation hides the outer ``"name"``.
    """
    s = raw_str.lstrip()
    if not s.startswith("{"):
        return None
    n = len(s)
    i = 1
    depth = 1
    expect_key = True
    while i < n and depth >= 1:
        ch = s[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if depth == 1 and expect_key:
            if ch == "}":
                break
            if ch == ",":
                i += 1
                continue
            if ch != '"':
                return None
            key, i = _scan_json_string(s, i)
            if key is None:
                return None
            while i < n and s[i] in " \t\r\n":
                i += 1
            if i >= n or s[i] != ":":
                return None
            i += 1
            while i < n and s[i] in " \t\r\n":
                i += 1
            if i >= n:
                return None
            if key == "name" and s[i] == '"':
                val, _ = _scan_json_string(s, i)
                if val is not None and val.strip():
                    return val.strip()
                return None
            if allow_input and key == "input":
                if s[i] == "{":
                    nested = _extract_top_level_json_name(s[i:], allow_input=False)
                    if nested:
                        return nested
                elif s[i] == '"':
                    val, _ = _scan_json_string(s, i)
                    if val is not None:
                        nested = _extract_top_level_json_name(val, allow_input=False)
                        if nested:
                            return nested
            expect_key = False
            continue
        if ch == '"':
            _, i = _scan_json_string(s, i)
            continue
        if ch in "{[":
            depth += 1
            i += 1
            continue
        if ch in "}]":
            depth -= 1
            i += 1
            continue
        if depth == 1 and ch == ",":
            expect_key = True
            i += 1
            continue
        i += 1
    return None


def is_external_taint_tool(tool_name: str, target_name: str = "") -> bool:
    """Return whether a tool call ingests untrusted external content for space-taint tracking."""
    if tool_name in ("web_fetch", "web_search") or tool_name.startswith(("browser_", "mcp__")):
        return True
    return (
        tool_name == "capability_call"
        and bool(target_name)
        and not target_name.startswith(("enable_capability", "capability_search", "desktop_"))
    )


def extract_capability_target(raw_args: Any) -> str:
    """Extract target capability name from live or persisted ``capability_call`` args.

    Handles plain dicts (``{"name": ...}``), DSH-wrapped non-dict ``rawInput``
    payloads (``{"input": ...}``), and truncated JSON strings from ledger events.
    """
    if isinstance(raw_args, dict):
        direct = raw_args.get("name")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()
        wrapped = raw_args.get("input")
        if isinstance(wrapped, dict):
            nested = wrapped.get("name")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
            return ""
        if isinstance(wrapped, str) and wrapped.strip():
            raw_str = wrapped.strip()
            try:
                parsed = json.loads(raw_str)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                nested = parsed.get("name")
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
                return ""
            if isinstance(parsed, str) and parsed.strip():
                return parsed.strip()
            found = _extract_top_level_json_name(raw_str, allow_input=False)
            if found:
                return found
            if not any(ch in raw_str for ch in ("{", "}", '"', ":", "\n", " ")):
                return raw_str
            return "<truncated>"
        return ""
    if isinstance(raw_args, str):
        raw_str = raw_args.strip()
        if not raw_str:
            return ""
        try:
            parsed = json.loads(raw_str)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            return _ledger_facade.extract_capability_target(parsed)
        if isinstance(parsed, str) and parsed.strip():
            return parsed.strip()
        found = _extract_top_level_json_name(raw_str, allow_input=True)
        if found:
            return found
        return "<truncated>"
    return ""


def _cron_job(row: sqlite3.Row | None) -> CronJob | None:
    if row is None:
        return None
    values = {name: row[name] for name in _CRON_COLUMNS}
    values["recurring"] = bool(values["recurring"])
    values["enabled"] = bool(values["enabled"])
    values["catch_up"] = bool(values["catch_up"])
    values["jitter_seconds"] = float(values["jitter_seconds"] or 0.0)
    values["missed_count"] = int(values["missed_count"] or 0)
    values["revision"] = int(values["revision"] or 0)
    values["schedule_revision"] = int(values["schedule_revision"] or 0)
    return CronJob(**values)


def _commission(row: sqlite3.Row | None) -> Commission | None:
    if row is None:
        return None
    return Commission(**{name: row[name] for name in _COMMISSION_COLUMNS})


def _session(row: sqlite3.Row | None) -> Session | None:
    if row is None:
        return None
    return Session(**{name: row[name] for name in _SESSION_COLUMNS})


def _agent(row: sqlite3.Row | None) -> Agent | None:
    if row is None:
        return None
    return Agent(**{name: row[name] for name in _AGENT_COLUMNS})


def _commission_archive(row: sqlite3.Row | None) -> CommissionArchive | None:
    if row is None:
        return None
    raw_artifacts = row["artifacts_json"]
    parsed_artifacts: tuple[dict[str, Any], ...] = ()
    if isinstance(raw_artifacts, str) and raw_artifacts:
        try:
            loaded = json.loads(raw_artifacts)
            if isinstance(loaded, list):
                parsed_artifacts = tuple(item for item in loaded if isinstance(item, dict))
        except ValueError:
            parsed_artifacts = ()
    return CommissionArchive(
        commission_id=str(row["commission_id"]),
        full_result=str(row["full_result"]) if row["full_result"] is not None else None,
        full_result_truncated=bool(row["full_result_truncated"]),
        plan_copy=str(row["plan_copy"]) if row["plan_copy"] is not None else None,
        plan_truncated=bool(row["plan_truncated"]),
        plan_approved_at=float(row["plan_approved_at"]) if row["plan_approved_at"] is not None else None,
        diff_relpath=str(row["diff_relpath"]) if row["diff_relpath"] is not None else None,
        artifacts=parsed_artifacts,
        updated_at=float(row["updated_at"] or 0.0),
    )


def _channel_binding(row: sqlite3.Row | None) -> ChannelBinding | None:
    if row is None:
        return None
    return ChannelBinding(**{name: row[name] for name in _CHANNEL_BINDING_COLUMNS})


# How a git worktree a task agent works in stands (``Tree.state``):
# ``making`` while it is being made (on record first, so that one a process
# left half made is found); ``active`` while its commission is worked on in
# it; ``landing`` once that reported done and what it changed is on its way
# into the project's directory (checked first where that is asked for, then
# waiting for its turn); ``resolving`` while the task agent merges what
# clashed; ``held`` when it is done and the user is to say whether it lands
# (the setting that asks first); ``unlanded`` when it could not be landed
# and the user is to say what becomes of it; ``kept`` once the user said
# they see to it themselves, and is not reminded of it again.
# (``discarding``: the user discarded it and its directory could not be removed
# then; nothing shows it any more, and it is removed when the host next starts.)
TREE_WAITING_FOR_PR = "pr_open"
TREE_STATES: tuple[str, ...] = (
    "making", "active", "landing", "resolving", "held", "unlanded", "kept", TREE_WAITING_FOR_PR, "discarding",
)
# Those that keep a project where it is (``Ledger.move_project``): what such
# a worktree holds is landed in the directory it was made from.
TREE_STATES_PENDING: frozenset[str] = frozenset(TREE_STATES) - {"kept", "discarding"}
# Those whose commission is over, and which wait for the user.
TREE_STATES_LEFT: frozenset[str] = frozenset({"held", "unlanded", "kept"})
# Those whose commission is done and stuck over them alone: it waits for the
# user to have what it changed landed (``Ledger.transition``'s
# ``unless_waiting_in_tree``). That is so only while the commission is stuck
# (``blocked``): taken up again, it is queued or at work while its worktree
# stays on record as it was left until it is at work in it. Not one the user
# sees to personally (``kept``): its commission may be at work in another.
TREE_STATES_WAITING: frozenset[str] = frozenset({"held", "unlanded"})
# Why a move is refused for that.
WAITS_IN_TREE_REFUSAL = "its changes wait in a worktree for the user"
# Why a move meant for one run of a commission is refused once that is not its run (``Ledger.transition``'s ``only_run``).
ANOTHER_RUN_REFUSAL = "another run of it than the one that was meant"
# Why a stop of what the user took back is refused where they told it more after that (``unless_told_since``).
TOLD_SINCE_REFUSAL = "it was told more after it was taken back"


@dataclass(frozen=True, slots=True)
class Tree:
    """One row of ``worktrees``: a git worktree made for a commission of a task agent that changes files beside others.

    ``id`` is the name of its directory (``paths.worktree_name``);
    ``project_dir`` the directory of the project it was made from, where
    what it holds is landed; ``repo_root`` the root of the repository
    that directory is in, as git named it when the worktree was made
    (empty where that is not on record: what is left of it once its
    repository is gone cannot then be told to be it, and is left alone);
    ``path`` the worktree and ``workdir`` the
    directory in it that stands for the project's; ``token`` what tells
    it from another made later at the same path (``worktrees.Worktree``).
    ``rounds`` counts how often the task agent was sent back to merge
    what clashed since landing was last begun, ``checks`` how often what
    it did was checked and sent back; ``conflicts`` the files that
    clashed last, ``reason`` why it was not landed.
    """

    id: str
    session_id: str | None
    commission_id: str | None
    lanlan_name: str
    project: str | None
    project_dir: str
    repo_root: str
    path: str
    workdir: str
    token: str
    state: str
    rounds: int
    checks: int
    conflicts: tuple[str, ...]
    reason: str
    created_at: float
    updated_at: float
    pr_remote: str = ""
    pr_base_branch: str = ""
    pr_repository: str = ""
    pr_url: str = ""
    pr_optional: int = 0
    pr_auto_repair: int = 0
    pr_last_auto_repair_head: str = ""
    # One that might have been landed either way (``pr_optional``), and is to be by a pull request since a report that
    # its task agent is done asked for one: until another report says otherwise.
    pr_asked: int = 0

    @property
    def by_pr(self) -> bool:
        """Whether what was changed in it goes by a pull request, and not into its project's directory.

        As its project or the user has it, or its task agent asked
        (``pr_asked``). One that may go either way (``pr_optional``) does
        not, until somebody says so; where that would go to stays on record
        all the while.
        """
        return bool(self.pr_repository) and not self.pr_optional

    @property
    def no_pr_any_more(self) -> bool:
        """Whether it might have gone by a pull request, and can go by none any more, having been merged some other way."""
        return bool(self.pr_remote) and not self.pr_repository

    def pr_target(self) -> dict[str, str] | None:
        """Return the destination of one that goes by a pull request."""
        if not self.by_pr:
            return None
        return {"remote": self.pr_remote, "base_branch": self.pr_base_branch, "repository": self.pr_repository}

    def pr_details(self) -> dict[str, Any]:
        """Return the delivery target and PR link shown on worktree and familiar cards."""
        return {
            **({"pr_target": target} if (target := self.pr_target()) else {}),
            # Its task agent asked for that, and no one else: the user may have it merged instead (``TreeWork.land_tree``).
            **({"pr_asked": True} if self.by_pr and self.pr_asked and not self.pr_url else {}),
            **({"pr_auto_repair": bool(self.pr_auto_repair)} if self.pr_repository and self.pr_url else {}),
            **({"pr_url": self.pr_url} if self.state in (
                TREE_WAITING_FOR_PR, "active", "landing", "resolving", "held", "unlanded",
            ) and self.pr_url else {}),
        }

    def to_json(self) -> dict[str, Any]:
        """Return it as a page shows it."""
        return {
            "id": self.id,
            "session_id": self.session_id,
            "commission_id": self.commission_id,
            "lanlan_name": self.lanlan_name,
            "project": self.project,
            "project_dir": self.project_dir,
            "path": self.path,
            "workdir": self.workdir,
            "state": self.state,
            "rounds": self.rounds,
            "checks": self.checks,
            "conflicts": list(self.conflicts),
            "reason": self.reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            **self.pr_details(),
        }


_TREE_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(Tree))
_TREE_UPDATABLE: frozenset[str] = frozenset(
    {
        "session_id", "commission_id", "repo_root", "path", "workdir", "token", "state", "rounds", "checks",
        "conflicts", "reason", "pr_remote", "pr_base_branch", "pr_repository", "pr_url", "pr_optional",
        "pr_auto_repair", "pr_last_auto_repair_head", "pr_asked",
    }
)


def _tree(row: sqlite3.Row | None) -> Tree | None:
    if row is None:
        return None
    values = {name: row[name] for name in _TREE_COLUMNS}
    try:
        listed = json.loads(values["conflicts"] or "[]")
    except ValueError:
        listed = []
    values["conflicts"] = tuple(str(item) for item in listed) if isinstance(listed, list) else ()
    return Tree(**values)


_MESSAGE_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(Message))
_WAKE_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(WakeRequest))
_TO_TELL_COLUMNS: tuple[str, ...] = tuple(item.name for item in fields(ToTell))


def _message(row: sqlite3.Row | None) -> Message | None:
    if row is None:
        return None
    values = {name: row[name] for name in _MESSAGE_COLUMNS}
    values["notify_when_done"] = bool(values["notify_when_done"])
    return Message(**values)


def _wake(row: sqlite3.Row | None) -> WakeRequest | None:
    if row is None:
        return None
    return WakeRequest(**{name: row[name] for name in _WAKE_COLUMNS})


def _to_tell_row(row: sqlite3.Row | None) -> ToTell | None:
    if row is None:
        return None
    values = {name: row[name] for name in _TO_TELL_COLUMNS}
    return ToTell(**{**values, "tainted": bool(row["tainted"]), "more": _load(row["more"])})


def body_hash(text: str) -> str:
    """Return what tells two notes with the same words apart from two with others: blank space does not count."""
    import hashlib

    return hashlib.sha256(" ".join(str(text).split()).encode("utf-8")).hexdigest()


def _hour_used(conn: sqlite3.Connection, from_session: str, kind: str, now: float, limit: int) -> float | None:
    """Return in how many seconds a session may write again, when it wrote ``limit`` of this kind within the hour; else None.

    Notes and questions are counted apart: each kind against a limit of
    its own. What was written in the hour before ``now``, and, as a clock
    that was set back by a little leaves it, in the hour after (see
    ``message_add``).
    """
    # (A question that was not asked after all, which is void, counts for
    # nothing; a note that was dropped was written all the same.)
    within = (
        "FROM messages WHERE from_session = ? AND kind = ? AND created_at >= ? AND created_at <= ? "
        "AND NOT (kind = 'ask' AND status = 'void')"
    )
    window = (from_session, kind, now - 3600.0, now + 3600.0)
    sent = conn.execute(f"SELECT COUNT(*) AS n {within}", window).fetchone()
    if sent is None or sent["n"] < limit:
        return None
    # Until so many of them are an hour old that fewer than ``limit`` are
    # left: the one that leaves ``limit - 1`` once it is. (More than
    # ``limit`` are in the hour where the clock was set back.)
    freed = conn.execute(
        f"SELECT created_at {within} ORDER BY created_at LIMIT 1 OFFSET ?", (*window, int(sent["n"]) - int(limit))
    ).fetchone()
    return min(3600.0, max(0.0, float(freed["created_at"]) + 3600.0 - now))


# The session an ``opened`` event was taken in: the one it names, or else
# the one its commission is worked on in (in a query that joins the two).
_OPENED_IN = (
    "COALESCE(CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$.session_id') END, "
    "commissions.session_id)"
)
# Whether that session has it yet: it was not begun anew since (``Session.begun_anew``).
_OPENED_YET = (
    "COALESCE(CASE WHEN json_valid(events.payload) THEN json_extract(events.payload, '$.begun_anew') END, 0) = "
    f"COALESCE((SELECT begun_anew FROM sessions WHERE sessions.id = {_OPENED_IN}), 0)"
)
# Whether a session (``copy``, an SQL expression) is a copy the host made to
# carry a commission on in: that commission's ``carried_on_in_copy`` event
# names it. The commission is the copy's, or the session's it was copied from
# (``source``) once it was handed back; looked for among those two sessions'
# commissions only, which the ledger finds by session.
_CARRIED_IN = (
    "EXISTS (SELECT 1 FROM commissions AS made JOIN events AS carried ON carried.commission_id = made.id "
    "WHERE made.session_id IN ({copy}, {source}) AND carried.type = 'carried_on_in_copy' "
    "AND json_valid(carried.payload) AND json_extract(carried.payload, '$.session_id') = {copy})"
)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _load(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {"text": text}
    return value if isinstance(value, dict) else {"value": value}


class SchemaLifecycleMixin:
    """Listeners, connection setup, schema migrations, reconcile, stop-owed sidecar, and transactions."""

    # -- listeners --------------------------------------------------------

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener(commission, previous_status)`` after every filing and status change.

        It runs on the event loop once the change is stored; ``previous`` is
        None for a commission just filed. What it raises is logged and
        dropped. Returns a callable that removes it again.
        """
        self._listeners.append(listener)

        def unsubscribe() -> None:
            try:
                self._listeners.remove(listener)
            except ValueError:
                pass  # Removed already; unsubscribing twice is fine.

        return unsubscribe

    def _notify(self, commission: Commission | None, previous: str | None) -> None:
        if commission is None:
            return
        for listener in list(self._listeners):
            try:
                listener(commission, previous)
            except Exception:  # noqa: BLE001 - a listener must not undo or block a stored change
                logger.exception("a ledger listener failed")

    def subscribe_rows(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener()`` on the event loop once rows of ``events`` are on record. Returns what removes it.

        Told after the transaction that wrote them, before whoever wrote them
        goes on: a listener that reads the rows after the last it read finds
        them, in the order of their ``rowid``. Not told what the rows are, nor
        for each: one call may stand for many.
        """
        held = (listener, asyncio.get_running_loop())
        self._rows_listeners.append(held)

        def unsubscribe() -> None:
            try:
                self._rows_listeners.remove(held)
            except ValueError:
                pass  # Unsubscribed already: nothing to do.

        return unsubscribe

    def _tell_rows_written(self) -> None:
        """Tell each listener, on the loop it subscribed on, that rows are on record. From whichever thread wrote them."""
        for listener, loop in list(self._rows_listeners):
            try:
                loop.call_soon_threadsafe(listener)
            except RuntimeError:
                # The loop is closed: nobody is there to be told.
                pass

    def subscribe_moves(self, listener: Callable[[str, Session, Session], None]) -> None:
        """Call ``listener(commission_id, was, now)`` on the event loop once a commission is on record as another session's.

        ``was`` and ``now`` are the two sessions as they stood then. However it
        came about (a copy that handed it back, a member merged into another),
        once for each move, in their order; told as ``subscribe_rows`` tells:
        after the transaction, before whoever wrote it goes on, and also where
        they were cancelled meanwhile. What it raises is logged and dropped.
        (Of ``run`` only: nothing written with ``run_sync`` moves one.)
        """
        self._moves_listeners.append(listener)

    def _tell_moved(self, moved: list[tuple[str, Session, Session]]) -> None:
        for listener in list(self._moves_listeners):
            for commission_id, was, now in moved:
                try:
                    listener(commission_id, was, now)
                except Exception:  # noqa: BLE001 - a listener must not undo or block a stored move
                    logger.exception("a listener for moved commissions failed")

    def subscribe_notes(self, listener: Callable[[], None]) -> None:
        """Call ``listener()`` on the event loop whenever a note of one session for another is on record, or a time a commission set.

        Whoever hands the notes over is told by this that there is one to
        hand over, or something due at a time it may not know of: not by
        whoever asked for it, who may have been cancelled while it was
        written and is not there to say so.
        """
        self._note_listeners.append(listener)

    def _note_written(self) -> None:
        for listener in list(self._note_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - a listener must not undo or block a stored note
                logger.exception("a listener for written notes failed")

    # -- lifecycle --------------------------------------------------------

    @property
    def opened(self) -> bool:
        return self._conn is not None

    def _connect(self) -> None:
        source = self._path_source
        path = source() if callable(source) else source
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = _ledger_facade.sqlite3.connect(
            str(path),
            timeout=_ledger_facade._BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            conn.row_factory = _ledger_facade.sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # As the ledger was left: 0 for one that is made now.
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            from nekopower.host.channel_adapter import EXTERNAL_CHANNEL_SCHEMA
            from nekopower.host.governance_schema import GOVERNANCE_SCHEMA
            from nekopower.host.outside_records import OUTSIDE_SCHEMA

            conn.executescript(
                _ledger_facade._SCHEMA + _ledger_facade.call_audit.SCHEMA + EXTERNAL_CHANNEL_SCHEMA + GOVERNANCE_SCHEMA + OUTSIDE_SCHEMA
            )
            self._add_columns(conn)
            # Not in the script above: in a ledger of an earlier build the
            # column is only there once it was added.
            conn.execute("CREATE INDEX IF NOT EXISTS commissions_by_session ON commissions (session_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_by_forked_from ON sessions (forked_from)")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_by_agent ON sessions (agent_id)")
            for statement in INBOUND_STATE_INDEXES:
                conn.execute(statement)
            if version < _ledger_facade._SESSIONS_SINCE_VERSION:
                # Only a ledger of a build without sessions. In one of this
                # build a commission without a session was never given one
                # (the process ended in between, or was shutting down): it
                # is given one when it is taken up, its project's if it has
                # a project, which a session under its own id would not be.
                self._give_sessions(conn)
            if version < _ledger_facade._PRESETS_SINCE_VERSION:
                # The sessions a build without presets made: each has the
                # one its kind has. (One made above has it already.) Before
                # the version is written, so one cut off here is made again.
                for kind, preset in PRESET_OF_KIND.items():
                    conn.execute("UPDATE sessions SET preset = ? WHERE kind = ? AND preset = ''", (preset, kind))
            if version < _ledger_facade._LEADERS_SINCE_VERSION:
                # The sessions of projects a build without leaders made: each
                # did its project's work, and goes on doing it as a member,
                # with the preset it has. (One statement: done, or not at all.)
                conn.execute(
                    "UPDATE sessions SET kind = 'line', preset = CASE WHEN preset = '' THEN 'general' "
                    "ELSE preset END WHERE kind = 'project'"
                )
            if version < _ledger_facade._AGENTS_SINCE_VERSION:
                # The sessions a build without task agents of their own made: each that is one's
                # own is that of a task agent of its id and name. (One made above has its already.)
                self._give_agents(conn)
            if version < _ledger_facade._NO_READS_SINCE_VERSION:
                # A build before this one put a leader's new member that only read on record as
                # that (``seat`` ``reads``), to ask the user about it once it could change files.
                # Every new member is asked about as it is made by now, and none is put on record
                # so: such a row works in its project's directory like any member there, and is
                # seated and takes its turn by the tools it starts with.
                conn.execute("UPDATE sessions SET seat = '' WHERE seat = 'reads'")
            if version < _ledger_facade._INBOUND_STATE_SINCE_VERSION:
                # The inbound messages of a build that kept their dispatch state in
                # ``dispatch_pending`` and the approval payloads: each is given its
                # state on its own row. All of it or none, before the version is
                # written, so one cut off here is made again.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    _ledger_facade.backfill_inbound_state_conn(conn, now=self._clock())
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            if version < _ledger_facade._TO_TELL_SINCE_VERSION:
                # All of it or none, before the version is written, so one cut off here is made again.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._fill_to_tell(conn)
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            conn.execute(f"PRAGMA user_version={_ledger_facade._SCHEMA_VERSION}")
            # Where the file stands, before this process writes to it.
            high = conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS written, COALESCE(MAX(fired_order), 0) AS fired FROM wake_requests"
            ).fetchone()
            # (What was there when it was first read, should it be read
            # again: a stop that came before then is not to reach further
            # because the file could only be opened later.)
            if self._opened_high is None:
                self._opened_high = int(high["written"])
            self._notes_high = max(self._notes_high or 0, int(high["written"]))
            self._fired_high = max(self._fired_high, int(high["fired"]))
            self._reconcile(conn, path)
        except BaseException:
            # Not kept half-opened: the next ``open`` starts over.
            conn.close()
            raise
        self.path = path
        self._conn = conn

    @staticmethod
    def _add_columns(conn: sqlite3.Connection) -> None:
        """Give a ledger made by an earlier build the columns added since (``_ADDED_COLUMNS``, ``_ADDED_SESSION_COLUMNS``)."""
        for table, added in (("commissions", _ledger_facade._ADDED_COLUMNS), ("sessions", _ledger_facade._ADDED_SESSION_COLUMNS),
                             ("agents", (("pinned_at", "REAL"),)),
                             ("host_calls", (("grant_id", "TEXT"), ("scope_ref", "TEXT"))),
                             ("worktrees", (("repo_root", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_remote", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_base_branch", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_repository", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_optional", "INTEGER NOT NULL DEFAULT 0"),
                                            ("pr_url", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_auto_repair", "INTEGER NOT NULL DEFAULT 0"),
                                            ("pr_last_auto_repair_head", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_asked", "INTEGER NOT NULL DEFAULT 0"))),
                             ("cron_jobs", (("revision", "INTEGER NOT NULL DEFAULT 0"),
                                            ("schedule_revision", "INTEGER NOT NULL DEFAULT 0"),
                                            ("claim_token", "TEXT"))),
                             ("outside_sessions", (("card_title", "TEXT NOT NULL DEFAULT ''"), ("times", "TEXT NOT NULL DEFAULT '{}'"))),
                             ("channel_policies", (("expand_cross_group", "INTEGER NOT NULL DEFAULT 0"),)),
                             ("channel_messages", (("chat_type", "TEXT NOT NULL DEFAULT 'group'"),
                                                   ("lanlan_name", "TEXT NOT NULL DEFAULT ''"),
                                                   ("dispatch_pending", "INTEGER NOT NULL DEFAULT 0"),
                                                   ("prefilter_passed", "INTEGER NOT NULL DEFAULT 0"),
                                                   *INBOUND_STATE_COLUMNS)),
                             ("channel_outbox", (("chat_type", "TEXT NOT NULL DEFAULT 'group'"),
                                                 ("peer_sender_id", "TEXT NOT NULL DEFAULT ''"),
                                                 ("lease_token", "TEXT NOT NULL DEFAULT ''"))),
                             ("budget_usage_ledger", (("platform", "TEXT NOT NULL DEFAULT ''"),
                                                      ("chat_type", "TEXT NOT NULL DEFAULT ''"),
                                                      ("lease_token", "TEXT NOT NULL DEFAULT ''")))):
            present = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in added:
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        # Likewise the wake requests of a build that did not yet tell handed over from taken.
        wakes = {row["name"] for row in conn.execute("PRAGMA table_info(wake_requests)")}
        if wakes and "taken_at" not in wakes:
            # Both or neither: with the column there and its rows not
            # filled in (the process ended in between), the next start
            # would find nothing to do, and take what that build had handed
            # over for something that was on its way.
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("ALTER TABLE wake_requests ADD COLUMN taken_at REAL")
                # What that build had handed over it took for taken: it stays
                # so, and is not handed over a second time as something that
                # was on its way.
                conn.execute("UPDATE wake_requests SET taken_at = fired_at WHERE status = 'fired'")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        if wakes and "fired_order" not in wakes:
            # In what order they were handed over, apart from when
            # (``_fire``). Rows without it were handed over before all that
            # have it.
            conn.execute("ALTER TABLE wake_requests ADD COLUMN fired_order INTEGER")

    def _give_sessions(self, conn: sqlite3.Connection) -> None:
        """Give every task agent commission of an earlier build the session it had.

        Before sessions were rows of their own, a commission's id was the id
        of its session. Such a commission gets a session of that very id,
        with the directories the commission has on record, so nothing on
        the disk moves and it is taken up again where it was. A session
        whose transcript was removed since, being old, is ``cleared``.
        All in one transaction; a ledger opened again has nothing left to do.
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT * FROM commissions WHERE route = 'task_agent' AND session_id IS NULL "
                "ORDER BY created_at, rowid"
            ).fetchall()
            for row in rows:
                if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (row["id"],)).fetchone() is None:
                    cleaned = conn.execute(
                        "SELECT MAX(ts) AS ts FROM events WHERE commission_id = ? AND type = 'session_cleaned'",
                        (row["id"],),
                    ).fetchone()
                    # Cleaned, and not taken up again since.
                    cleared = cleaned["ts"] is not None and cleaned["ts"] >= row["updated_at"]
                    self._insert_session(
                        conn,
                        {
                            "id": row["id"],
                            "name": f"{row['title']}-{row['id'][:6]}",
                            "lanlan_name": row["lanlan_name"],
                            "kind": "child" if row["parent_id"] else "single",
                            "project": row["project"],
                            "workdir": row["workdir"],
                            "session_dir": row["session_dir"],
                            "runtime": row["runtime"],
                            "parent_id": row["parent_id"],
                            "status": "cleared" if cleared else "closed",
                            "created_at": row["created_at"],
                            "last_active_at": row["updated_at"],
                        },
                    )
                self._set_session(conn, row["id"], row["id"])
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        if rows:
            logger.info("ledger: %d commission(s) of an earlier build given their sessions", len(rows))

    @staticmethod
    def _give_agents(conn: sqlite3.Connection) -> None:
        """Give every session of an earlier build that is a task agent's own the task agent it is.

        One of the session's id and name, which works in that session.
        All in one transaction, before the version is written: one cut
        off here is done again, and a ledger opened again has nothing
        left to do.
        """
        marks = ", ".join("?" for _ in AGENT_KINDS)
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT OR IGNORE INTO agents (id, lanlan_name, name, session_id, created_at) "
                f"SELECT id, lanlan_name, name, id, created_at FROM sessions WHERE agent_id IS NULL AND kind IN ({marks})",
                AGENT_KINDS,
            )
            given = conn.execute(
                f"UPDATE sessions SET agent_id = id WHERE agent_id IS NULL AND kind IN ({marks})", AGENT_KINDS
            ).rowcount
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        if given:
            logger.info("ledger: %d session(s) of an earlier build given their task agents", given)

    def _reconcile(self, conn: sqlite3.Connection, path: Path) -> None:
        """Fail what a previous host process left unfinished.

        Nobody is working on those commissions any more. A blocked one stays
        blocked, and a deferred one stays as it is: until its deadline its
        plugin's result may still arrive, and past it the task brain's sweep
        fails it with the same report as when the host kept running.
        Questions of the failed ones that were never sent are dropped. With a
        ``reconcile_report``, the row it builds for a failed commission is
        stored along with the change, so she learns of it; and of one that
        failed as an earlier process was shut down, which nobody is told as
        a rule, where its task agent had reported something done that nobody
        was told (``reported``). All of it is one
        transaction, so no status changes without its event. No runtime of
        this process has opened a session yet: every session an earlier one
        left open is ``closed``, what was said in it being on the disk.

        A commission that rests stays as it is, too: nobody was at work on
        it when the process ended, and what it waits for is on record
        (``wake_requests``) and wakes it in this process as it would have
        in that one.

        What an earlier process had put on record as handed to a
        commission, and never saw taken, was on its way when that process
        ended: it is pending again, before anything is failed, so that
        what belongs to a commission that is failed here goes with it and
        the notes other sessions wrote are handed over anew (to whatever
        their session is at in this process).
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("UPDATE host_calls SET status='interrupted', ended_at=? WHERE status='running'",
                         (self._clock(),))
            conn.execute(
                "UPDATE cron_jobs "
                "SET last_status = CASE WHEN last_status = 'dispatching' THEN 'interrupted' ELSE last_status END, "
                "claim_token = NULL, updated_at = ?, revision = revision + 1 "
                "WHERE claim_token IS NOT NULL OR last_status = 'dispatching'",
                (self._clock(),),
            )
            _ledger_facade.call_audit.reclaim(conn, self._clock())
            marks = ", ".join("?" for _ in LIVE_SESSION_STATUSES)
            conn.execute(
                f"UPDATE sessions SET status = 'closed', "
                f"last_active_at = CASE WHEN kind = 'dialogue' THEN MAX(last_active_at, ?) ELSE last_active_at END "
                f"WHERE status IN ({marks})",
                (self._clock(), *sorted(LIVE_SESSION_STATUSES)),
            )
            # A stop of everything that could not drop what waited, in a
            # process that ended before it made up for that: dropped now,
            # before any of it is made pending again or handed over.
            owed = self._stop_owed(path)
            if owed is not None:
                self._void_all(conn, owed[1], self._upto(owed[0]))
            on_its_way = conn.execute(
                "SELECT wake_requests.id AS id FROM wake_requests "
                "JOIN commissions ON commissions.id = wake_requests.fired_into "
                "WHERE wake_requests.status = 'fired' AND wake_requests.taken_at IS NULL "
                "AND COALESCE(commissions.host_instance, '') != ?",
                (self.instance,),
            ).fetchall()
            self._unfire(conn, [int(row["id"]) for row in on_its_way], None, "")
            rows = conn.execute(
                "SELECT id FROM commissions WHERE status IN ('queued','working','waiting_user') "
                "AND COALESCE(host_instance, '') != ? "
                "AND deferred_until IS NULL "
                "AND NOT (status = 'working' AND resting_since IS NOT NULL)",
                (self.instance,),
            ).fetchall()
            def told(commission: Commission) -> None:
                report = self._reconcile_report(commission) if self._reconcile_report is not None else None
                if report is None:
                    return
                self._outbox_insert(conn, commission.id, report[0], report[1])
                kept = kept_of(commission.reported)
                if kept is not None:
                    # Said by that, as far as there is room; whole, it is kept as what came of the commission.
                    if whole := after(whole_of(kept), "")["text"]:
                        self._save_archive_full_result_conn(conn, commission.id, full_result=whole)
                    self._write(conn, commission.id, {"reported": told_by_now(kept)})

            for item in map(_commission, conn.execute(
                "SELECT * FROM commissions WHERE status = 'failed' AND status_reason = ? AND reported <> ''", (HOST_SHUT_DOWN_REASON,)
            ).fetchall()):
                kept = kept_of(item.reported) if item is not None else None
                if after(kept, "")["text"]:
                    told(item)
            for row in rows:
                moved = self._transition(conn, row["id"], "failed", HOST_ENDED_REASON, {})
                if moved.applied and moved.commission is not None:
                    told(moved.commission)
                # A question it asked and that never went out can no longer be
                # answered; it must not reach her now.
                conn.execute(
                    "DELETE FROM outbox WHERE commission_id = ? AND kind = 'question' AND sent_at IS NULL",
                    (row["id"],),
                )
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        if owed is not None:
            # Only the note that was made up for here: one of a later stop
            # written meanwhile (a stop that was cancelled as this was being
            # opened) is that stop's, and stays for whoever makes up for it.
            with self._stop_note_lock:
                if self._stop_owed(path) == owed:
                    self._forget_stop_owed(path)
        if rows:
            logger.info("ledger: %d unfinished commission(s) of an earlier run marked failed", len(rows))

    # -- a stop of everything that could not be written ---------------------
    #
    # Dropping what waits is a write to this file. Where that write fails
    # (the disk is full, the file is locked), the host keeps the stop in
    # mind and makes up for it before it hands anything over; a process
    # that ends before then would leave nothing of the stop. So it is
    # noted in a file next to the ledger, and settled when the ledger is
    # next opened.

    @staticmethod
    def _stop_owed_file(path: Path) -> Path:
        return path.with_name(path.name + ".stop-owed")

    def note_stop_owed(self, upto: int, reason: str) -> None:
        """Note, outside the ledger, that the notes written up to one are to be dropped. Blocking.

        ``upto`` is what ``notes_mark`` said when the stop came. A note of
        a later stop is not replaced by one of an earlier stop (two stops
        may get here in the other order), and the note that is there stays
        whole until the new one is: written beside it first, then put in
        its place. Cut off half way, the next process would find no note
        at all, and none of the stops.
        """
        # Next to where the ledger is, opened or not: a ledger that could
        # not be opened (its file is locked, say) is the very case in which
        # the stop cannot be written into it.
        path = self._where()
        target = self._stop_owed_file(path)
        # By its number, where that is known: the next process is not to
        # take "all that was there when the ledger was opened" for all
        # that is there by then. (Where the file was never read, that is
        # what stays noted, and the next process, which reads it, drops
        # what is there: this one wrote nothing.)
        upto = self._marked(upto)
        # Read, compared and written with nothing else at the note
        # meanwhile (``_reconcile`` removes the one it made up for).
        with self._stop_note_lock:
            noted = self._stop_owed(path)
            if noted is not None and _ledger_facade._covers(noted[0], upto):
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            beside = target.with_name(target.name + ".tmp")
            with beside.open("w", encoding="utf-8") as file:
                file.write(json.dumps({"upto": upto, "reason": str(reason)}))
                file.flush()
                os.fsync(file.fileno())
            os.replace(beside, target)

    def clear_stop_owed(self, upto: int | None = None) -> None:
        """Forget that note: the stop is on record in the ledger. Blocking.

        With ``upto`` (the stop that was made up for), only a note of
        that stop or an earlier one: what a later stop noted meanwhile is
        that stop's to forget.
        """
        path = self._where()
        with self._stop_note_lock:
            if upto is not None:
                noted = self._stop_owed(path)
                if noted is not None and noted[0] > self._marked(upto):
                    return
            self._forget_stop_owed(path)

    def _where(self) -> Path:
        """Return where the file of the ledger is, whether or not it was opened."""
        if self.path is not None:
            return self.path
        source = self._path_source
        return Path(source() if callable(source) else source)

    def _marked(self, mark: int) -> int:
        """Return a mark as it is noted next to the ledger: by its number once the file was read, else as it is."""
        return self._upto(mark) if self._opened_high is not None else int(mark)

    def _upto(self, mark: int) -> int:
        """Return the number of the wake request that a mark of ``notes_mark`` stands for."""
        if int(mark) == _ledger_facade.AS_OPENED:
            return self._opened_high or 0
        return int(mark)

    def notes_mark(self) -> int:
        """Return a mark of all the notes this ledger holds so far. Not blocking.

        The number of the last wake request written for a note (they are
        numbered in the order they are written): a stop of everything
        drops the notes up to it, and none that is written afterwards.
        Not a time: the clock of the computer is set back now and then,
        and a note written before a stop would then pass for one written
        after it. Asked without reading the file, which a stop cannot wait
        for and may not be able to read; before the ledger is opened it is
        ``AS_OPENED``, all that is in the file when it is.
        """
        return _ledger_facade.AS_OPENED if self._notes_high is None else self._notes_high

    def _forget_stop_owed(self, path: Path) -> None:
        try:
            self._stop_owed_file(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("removing the note of a stop that was made up for failed", exc_info=True)

    def _stop_owed(self, path: Path) -> tuple[int, str] | None:
        try:
            noted = json.loads(self._stop_owed_file(path).read_text(encoding="utf-8"))
            return int(noted["upto"]), str(noted.get("reason") or "")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, KeyError):
            logger.warning("the note of a stop that was not written cannot be read; it is left alone", exc_info=True)
            return None

    async def open(self) -> None:
        """Open the file if it is not open yet."""
        if self._conn is not None:
            return
        async with self._open_lock:
            if self._conn is not None:
                return
            if self._closed:
                raise RuntimeError("the ledger is closed")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nekopower-ledger")
            await asyncio.get_running_loop().run_in_executor(self._executor, self._connect)

    async def close(self) -> None:
        """Close the file. A closed ledger cannot be reopened."""
        self._closed = True
        executor, self._executor = self._executor, None
        if executor is None:
            return

        def shut() -> None:
            conn, self._conn = self._conn, None
            if conn is not None:
                conn.close()

        try:
            await asyncio.get_running_loop().run_in_executor(executor, shut)
        finally:
            executor.shutdown(wait=False)

    async def run(
        self, work: Callable[[sqlite3.Connection], T], *, written: Callable[[T], None] | None = None
    ) -> T:
        """Run ``work(connection)`` on the ledger thread, inside one transaction.

        ``written`` is called with what it returned once the transaction
        is on record, on that thread: for what is to be noted of a write
        whether or not whoever asked for it is still there to hear of it
        (cancelled meanwhile, the thread goes on and writes all the same).
        """
        await self.open()
        executor = self._executor
        if executor is None:
            raise RuntimeError("the ledger is closed")
        loop = asyncio.get_running_loop()

        def call() -> T:
            conn = self._conn
            if conn is None:
                raise RuntimeError("the ledger is closed")
            conn.execute("BEGIN IMMEDIATE")
            self._wrote_events = False
            self._moved = []
            try:
                result = work(conn)
                conn.execute("COMMIT")
            except BaseException:
                self._wrote_events = False
                self._moved = []
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            if self._moved:
                moved, self._moved = self._moved, []
                try:
                    loop.call_soon_threadsafe(self._tell_moved, moved)
                except RuntimeError:
                    # The loop is closed: nobody is there to be told.
                    pass
            if self._wrote_events:
                self._wrote_events = False
                self._tell_rows_written()
            if written is not None:
                written(result)
            return result

        return await loop.run_in_executor(executor, call)

    async def takes_writes(self) -> bool:
        """Whether something can be put on record this moment, found out by doing so: the version it has is written once more.

        That a transaction can be begun, and ended with nothing in it, says
        only that nobody else holds the ledger: a full disk shows as
        something is written.
        """

        def work(conn: sqlite3.Connection) -> None:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            conn.execute(f"PRAGMA user_version={version}")

        try:
            await self.run(work)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the answer
            return False
        return True

    async def read(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Run ``work(connection)`` on a worker thread, over a connection of its own that only reads.

        For what takes long to add up: the ledger's thread, which every
        write waits for, goes on meanwhile. ``work`` sees the ledger as it
        was at one moment. No more than two at a time, and the others
        wait: the threads are those the rest of the host uses as well.
        """
        await self.open()
        path = self._where()

        def call() -> T:
            conn = _ledger_facade.sqlite3.connect(
                str(path), timeout=_ledger_facade._BUSY_TIMEOUT_SECONDS, isolation_level=None
            )
            try:
                conn.row_factory = _ledger_facade.sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                conn.execute("BEGIN")
                return work(conn)
            finally:
                conn.close()

        from utils.asyncio_executor import to_thread_through_cancellation

        async with self._reading:
            # (Given up on, the thread reads on: its place is taken until it is done.)
            return await to_thread_through_cancellation(call)

    def run_sync(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Synchronously run ``work(connection)`` on the ledger thread inside one transaction."""
        if self._closed:
            raise RuntimeError("the ledger is closed")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nekopower-ledger")
        executor = self._executor

        def call() -> T:
            if self._conn is None:
                self._connect()
            conn = self._conn
            if conn is None:
                raise RuntimeError("the ledger is closed")
            conn.execute("BEGIN IMMEDIATE")
            self._wrote_events = False
            try:
                result = work(conn)
                conn.execute("COMMIT")
            except BaseException:
                self._wrote_events = False
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            if self._wrote_events:
                self._wrote_events = False
                self._tell_rows_written()
            return result

        return executor.submit(call).result()
