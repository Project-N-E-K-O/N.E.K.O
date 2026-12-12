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

"""The commission ledger: one SQLite file, written only by the host.

``<data root>/nekopower/ledger.db`` holds these tables:

* ``commissions`` - one row per commission (design section 5).
* ``sessions``    - one row per task agent session: a conversation that can
  be gone on with. A commission is given to a session (``session_id``), and
  a session takes several, one after the other: the session of a project
  takes every commission filed under it. See ``Session``. What the model
  requests of a session used is added up with the session and with the
  commission worked on in it (``Ledger.add_usage``). A session has a preset,
  changed through ``Ledger.change_preset`` alone, and a card (its title,
  what it takes, a summary), written through ``Ledger.write_card`` alone.
* ``agents``      - one row per task agent that lasts: a project's leader,
  a member of a project, one of a commission that belongs to no project.
  It has a name and the session it works in now (``session_id``); the
  sessions it worked in before stay on record and are its past. See
  ``Agent``. One the user dismissed, or that had no work for a while, is
  shelved: it takes no work until the user recalls it.
* ``agent_events`` - what happened to a task agent that is no event of a
  commission: its preset was changed, it was dismissed, it was recalled.
* ``events``      - what happened to a commission, in order; the commission
  board replays it.
* ``outbox``      - reports for the main server. A report is written here
  first and sent afterwards, so a failed send can be retried.
* ``preferences`` - task preferences (section 5.1); see ``preferences.py``.
* ``messages``    - what one session wrote to another, and what the host
  tells a session of another's turn. Written here first and handed over
  afterwards, as a report is. See ``Message``.
* ``wake_requests`` - who is to be woken, why and when: a message that is
  to be handed over, a time a task agent set for itself. See ``WakeRequest``
  and ``wakes.py``, which carries them out.

A commission's status changes in exactly one place, ``Ledger.transition``,
which allows only the moves in ``ALLOWED_TRANSITIONS``. A stopped commission
has no way out of ``cancelled``: a result that arrives late is refused there
and nowhere else needs to check.

The file is opened on first use, never at startup. All SQLite work runs on
one worker thread, so the event loop never waits for the disk and there is a
single writer.

``subscribe`` registers a callable that is told, on the event loop and after
the change is stored, whenever a commission is filed or its status changes.
The task HUD is fed from it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, TypeVar

from nekopower.host import call_audit, growth
from nekopower.host.inbound_state import (
    INBOUND_STATE_COLUMNS,
    INBOUND_STATE_INDEXES,
    backfill_inbound_state_conn,
)
from nekopower.host.paths import same_directory
from nekopower.host.timeline import parse_cursor, question_text, read_before, read_timeline, read_waits

logger = logging.getLogger(__name__)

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
    "queued": frozenset({"working", "waiting_user", "failed", "cancelled"}),
    # Queued again when its idle session was closed while its own task agents
    # worked, and one of their results is to take it up again.
    "working": frozenset({"waiting_user", "queued", "done", "blocked", "failed", "cancelled"}),
    # Queued when its session was closed while it waited and the answer
    # finds no free place.
    "waiting_user": frozenset({"working", "queued", "failed", "cancelled"}),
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
SESSION_KIND_DIALOGUE = "dialogue"
SESSION_KINDS: tuple[str, ...] = ("project", "line", "single", "child", "fork", SESSION_KIND_DIALOGUE)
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
AGENT_KINDS: tuple[str, ...] = ("project", "line", "single", SESSION_KIND_DIALOGUE)
# Those of them that are shelved for having been out of use for long: a leader
# and a dialogue session are not.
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
SOURCES: tuple[str, ...] = ("dispatch", "promised", "task_agent", "session", "ask", "cron")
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
# Why what a commission asked to be woken for is dropped with it.
COMMISSION_OVER_REASON = "its commission is over"

# Why a commission left unfinished by an earlier host process failed.
HOST_ENDED_REASON = "the host process ended before this finished"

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
# reservation names the claim it was made under; earlier rows are given theirs.)
_SCHEMA_VERSION = 20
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
    if stop == AS_OPENED:
        return True
    return other != AS_OPENED and stop >= other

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
    agent_id TEXT,
    forked_event_rowid INTEGER,
    model_set TEXT NOT NULL DEFAULT '',
    adhoc INTEGER NOT NULL DEFAULT 0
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
    recalled_at REAL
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
    owner_extract_progress TEXT NOT NULL DEFAULT '',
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
        except ValueError:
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
        effective = lifetime if math.isinf(lifetime) else session_idle_lifetime(session, lifetime)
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
    ("agent_id", "TEXT"),
    ("forked_event_rowid", "INTEGER"),
    ("model_set", "TEXT NOT NULL DEFAULT ''"),
    ("adhoc", "INTEGER NOT NULL DEFAULT 0"),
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
_SESSION_GIVEN: frozenset[str] = frozenset(_SESSION_COLUMNS) - {"agent_id", "model_set"}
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
            return extract_capability_target(parsed)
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

    def pr_target(self) -> dict[str, str] | None:
        """Return the destination fixed for this worktree when it was made."""
        if not self.pr_repository or self.pr_optional:
            return None
        return {"remote": self.pr_remote, "base_branch": self.pr_base_branch, "repository": self.pr_repository}

    def pr_details(self) -> dict[str, Any]:
        """Return the delivery target and PR link shown on worktree and familiar cards."""
        return {
            **({"pr_target": target} if (target := self.pr_target()) else {}),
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
        "pr_auto_repair", "pr_last_auto_repair_head",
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


class Ledger:
    """Asynchronous face of the ledger file. See the module docstring."""

    def __init__(
        self,
        path: Path | Callable[[], Path],
        *,
        clock: Callable[[], float] = time.time,
        reconcile_report: ReconcileReport | None = None,
    ) -> None:
        self._path_source = path
        self._clock = clock
        self._reconcile_report = reconcile_report
        self._listeners: list[Listener] = []
        # Held while the note of a stop that could not be written, next to
        # the ledger, is read and written or removed: by the ledger's
        # thread as it is opened, and by whoever notes or forgets a stop.
        self._stop_note_lock = threading.Lock()
        # Told that a note was written (``subscribe_notes``).
        self._note_listeners: list[Callable[[], None]] = []
        # Counts the times wake requests were put on record as handed over
        # (``fired_order``): what was handed over earlier and what later is
        # told by it, and not by the clock of the computer, which is set
        # back now and then. Goes on from what the file has when it is
        # opened. See ``fired_mark``.
        self._fired_high = 0
        # The number of the last wake request in the file when it was
        # opened, and of the last one this ledger is known to have written
        # for a note since (``notes_mark``); None until it is opened.
        self._opened_high: int | None = None
        self._notes_high: int | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._conn: sqlite3.Connection | None = None
        self._open_lock = asyncio.Lock()
        self._closed = False
        # Latest committed cron claim state per job_id: (claim_token, schedule_revision, expires_at, enabled).
        self._cron_claims: dict[str, tuple[str | None, int, float | None, bool, int, int]] = {}
        # Tells this process's rows from those a previous process left behind.
        self.instance = uuid.uuid4().hex
        self.path: Path | None = None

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
        conn = sqlite3.connect(
            str(path),
            timeout=_BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # As the ledger was left: 0 for one that is made now.
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            from nekopower.host.channel_adapter import EXTERNAL_CHANNEL_SCHEMA
            from nekopower.host.governance_schema import GOVERNANCE_SCHEMA

            conn.executescript(_SCHEMA + call_audit.SCHEMA + EXTERNAL_CHANNEL_SCHEMA + GOVERNANCE_SCHEMA)
            self._add_columns(conn)
            # Not in the script above: in a ledger of an earlier build the
            # column is only there once it was added.
            conn.execute("CREATE INDEX IF NOT EXISTS commissions_by_session ON commissions (session_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_by_forked_from ON sessions (forked_from)")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_by_agent ON sessions (agent_id)")
            for statement in INBOUND_STATE_INDEXES:
                conn.execute(statement)
            if version < _SESSIONS_SINCE_VERSION:
                # Only a ledger of a build without sessions. In one of this
                # build a commission without a session was never given one
                # (the process ended in between, or was shutting down): it
                # is given one when it is taken up, its project's if it has
                # a project, which a session under its own id would not be.
                self._give_sessions(conn)
            if version < _PRESETS_SINCE_VERSION:
                # The sessions a build without presets made: each has the
                # one its kind has. (One made above has it already.) Before
                # the version is written, so one cut off here is made again.
                for kind, preset in PRESET_OF_KIND.items():
                    conn.execute("UPDATE sessions SET preset = ? WHERE kind = ? AND preset = ''", (preset, kind))
            if version < _LEADERS_SINCE_VERSION:
                # The sessions of projects a build without leaders made: each
                # did its project's work, and goes on doing it as a member,
                # with the preset it has. (One statement: done, or not at all.)
                conn.execute(
                    "UPDATE sessions SET kind = 'line', preset = CASE WHEN preset = '' THEN 'general' "
                    "ELSE preset END WHERE kind = 'project'"
                )
            if version < _AGENTS_SINCE_VERSION:
                # The sessions a build without task agents of their own made: each that is one's
                # own is that of a task agent of its id and name. (One made above has its already.)
                self._give_agents(conn)
            if version < _NO_READS_SINCE_VERSION:
                # A build before this one put a leader's new member that only read on record as
                # that (``seat`` ``reads``), to ask the user about it once it could change files.
                # Every new member is asked about as it is made by now, and none is put on record
                # so: such a row works in its project's directory like any member there, and is
                # seated and takes its turn by the tools it starts with.
                conn.execute("UPDATE sessions SET seat = '' WHERE seat = 'reads'")
            if version < _INBOUND_STATE_SINCE_VERSION:
                # The inbound messages of a build that kept their dispatch state in
                # ``dispatch_pending`` and the approval payloads: each is given its
                # state on its own row. All of it or none, before the version is
                # written, so one cut off here is made again.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    backfill_inbound_state_conn(conn, now=self._clock())
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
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
        for table, added in (("commissions", _ADDED_COLUMNS), ("sessions", _ADDED_SESSION_COLUMNS),
                             ("host_calls", (("grant_id", "TEXT"), ("scope_ref", "TEXT"))),
                             ("worktrees", (("repo_root", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_remote", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_base_branch", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_repository", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_optional", "INTEGER NOT NULL DEFAULT 0"),
                                            ("pr_url", "TEXT NOT NULL DEFAULT ''"),
                                            ("pr_auto_repair", "INTEGER NOT NULL DEFAULT 0"),
                                            ("pr_last_auto_repair_head", "TEXT NOT NULL DEFAULT ''"))),
                             ("cron_jobs", (("revision", "INTEGER NOT NULL DEFAULT 0"),
                                            ("schedule_revision", "INTEGER NOT NULL DEFAULT 0"),
                                            ("claim_token", "TEXT"))),
                             ("channel_policies", (("expand_cross_group", "INTEGER NOT NULL DEFAULT 0"),)),
                             ("channel_consolidation_cursors", (("owner_extract_progress", "TEXT NOT NULL DEFAULT ''"),)),
                             ("channel_messages", (("content_json", "TEXT NOT NULL DEFAULT '{}'"),
                                                   ("chat_type", "TEXT NOT NULL DEFAULT 'group'"),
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
        stored along with the change, so she learns of it. All of it is one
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
            call_audit.reclaim(conn, self._clock())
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
            for row in rows:
                moved = self._transition(conn, row["id"], "failed", HOST_ENDED_REASON, {})
                if moved.applied and moved.commission is not None and self._reconcile_report is not None:
                    report = self._reconcile_report(moved.commission)
                    if report is not None:
                        self._outbox_insert(conn, row["id"], report[0], report[1])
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
            if noted is not None and _covers(noted[0], upto):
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
        if int(mark) == AS_OPENED:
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
        return AS_OPENED if self._notes_high is None else self._notes_high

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

        def call() -> T:
            conn = self._conn
            if conn is None:
                raise RuntimeError("the ledger is closed")
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = work(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            if written is not None:
                written(result)
            return result

        return await asyncio.get_running_loop().run_in_executor(executor, call)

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
            try:
                result = work(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return result

        return executor.submit(call).result()

    # -- channel bindings (1:1 dialogue task agents) ----------------------

    def _get_channel_binding_work(
        self, conn: sqlite3.Connection, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        row = conn.execute(
            "SELECT * FROM channel_bindings WHERE lanlan_name = ? AND channel_kind = ? AND session_key = ?",
            (lanlan_name, channel_kind, session_key),
        ).fetchone()
        return _channel_binding(row)

    def _list_channel_bindings_work(
        self,
        conn: sqlite3.Connection,
        *,
        lanlan_name: str | None = None,
        channel_kind: str | None = None,
    ) -> list[ChannelBinding]:
        clauses: list[str] = []
        params: list[Any] = []
        if lanlan_name is not None:
            clauses.append("lanlan_name = ?")
            params.append(lanlan_name)
        if channel_kind is not None:
            clauses.append("channel_kind = ?")
            params.append(channel_kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM channel_bindings{where} ORDER BY updated_at DESC, id DESC",
            params,
        ).fetchall()
        return [item for item in (_channel_binding(row) for row in rows) if item is not None]

    def _bind_channel_session_work(
        self,
        conn: sqlite3.Connection,
        *,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
        expected_session_id: str | None = None,
    ) -> tuple[ChannelBinding, Session, bool]:
        if not lanlan_name or not lanlan_name.strip():
            raise ValueError("lanlan_name is required")
        if not channel_kind or not channel_kind.strip():
            raise ValueError("channel_kind is required")
        if not session_key or not session_key.strip():
            raise ValueError("session_key is required")
        now = self._clock()
        existing = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        if expected_session_id is not None:
            if existing is None or existing.session_id != expected_session_id:
                raise ValueError("channel_binding_rotated")
        if existing is not None:
            bound_session = _session(
                conn.execute("SELECT * FROM sessions WHERE id = ?", (existing.session_id,)).fetchone()
            )
            if bound_session is not None and bound_session.kind == SESSION_KIND_DIALOGUE and not rotate:
                if (
                    existing.runtime_set != runtime_set
                    or existing.memory_policy_json != memory_policy_json
                ):
                    conn.execute(
                        "UPDATE channel_bindings SET runtime_set = ?, memory_policy_json = ?, updated_at = ? "
                        "WHERE id = ?",
                        (runtime_set, memory_policy_json, now, existing.id),
                    )
                    updated = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
                    assert updated is not None
                    existing = updated
                return existing, bound_session, False
            # Orphaned binding or policy-tightened rotation: create a clean dialogue session under the same UNIQUE key.
            reused_agent_id: str | None = None
            preserved_name: str | None = None
            if bound_session is not None and rotate:
                reused_agent_id = bound_session.agent_id
                preserved_name = bound_session.name
                if reused_agent_id:
                    agent_row = _agent(
                        conn.execute("SELECT * FROM agents WHERE id = ?", (reused_agent_id,)).fetchone()
                    )
                    if agent_row is not None and agent_row.name:
                        preserved_name = agent_row.name
                # Release the user-visible display name on the rotated-out session so the new
                # clean session keeps the exact name (matching recall_agent) while old transcript stays isolated.
                conn.execute(
                    "UPDATE sessions SET name = ? WHERE id = ?",
                    (self._free_name(conn, lanlan_name, f"{bound_session.name} (past)"), bound_session.id),
                )
            keep_title = bound_session is not None and rotate and (
                bool(bound_session.title) or bound_session.title_by == "user"
            )
            keep_duty = bound_session is not None and rotate and (
                bool(bound_session.duty) or bound_session.duty_by == "user"
            )
            session_values: dict[str, Any] = {
                "name": preserved_name or name or f"messenger-{channel_kind}-{session_key}",
                "lanlan_name": lanlan_name,
                "kind": SESSION_KIND_DIALOGUE,
                "preset": PRESET_OF_KIND[SESSION_KIND_DIALOGUE],
                "runtime": runtime_set or "builtin",
                # Rotated sessions always allocate fresh session/work directories for the new session ID.
                "workdir": None if rotate else workdir,
                "session_dir": None if rotate else session_dir,
                "title": bound_session.title if keep_title else title,
                "duty": bound_session.duty if keep_duty else duty,
            }
            if keep_title:
                session_values["title_by"] = bound_session.title_by
            if keep_duty:
                session_values["duty_by"] = bound_session.duty_by
            if reused_agent_id:
                session_values["agent_id"] = reused_agent_id
            if bound_session is not None and rotate and bound_session.model_set:
                session_values["model_set"] = bound_session.model_set
            if session_id and not rotate:
                session_values["id"] = session_id
            recreated = self._insert_session(conn, session_values)
            if reused_agent_id:
                conn.execute(
                    "UPDATE agents SET session_id = ? WHERE id = ?",
                    (recreated.id, reused_agent_id),
                )
            conn.execute(
                "UPDATE channel_bindings SET session_id = ?, runtime_set = ?, memory_policy_json = ?, updated_at = ? "
                "WHERE id = ?",
                (recreated.id, runtime_set, memory_policy_json, now, existing.id),
            )
            updated = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
            assert updated is not None
            return updated, recreated, True

        target_session: Session | None = None
        if session_id:
            found = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if found is not None:
                if found.kind != SESSION_KIND_DIALOGUE:
                    raise ValueError(f"session {session_id!r} has kind {found.kind!r}, expected {SESSION_KIND_DIALOGUE!r}")
                if found.lanlan_name != lanlan_name:
                    raise ValueError(
                        f"session {session_id!r} belongs to {found.lanlan_name!r}, expected {lanlan_name!r}"
                    )
                if found.agent_id:
                    agent_row = _agent(
                        conn.execute("SELECT * FROM agents WHERE id = ?", (found.agent_id,)).fetchone()
                    )
                    if agent_row is not None and agent_row.session_id != found.id:
                        raise ValueError("session_not_current")
                target_session = found
            owner_row = conn.execute(
                "SELECT lanlan_name, channel_kind, session_key FROM channel_bindings WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if owner_row is not None and (
                owner_row["lanlan_name"],
                owner_row["channel_kind"],
                owner_row["session_key"],
            ) != (lanlan_name, channel_kind, session_key):
                raise ValueError("session_already_bound")
        if target_session is None:
            session_values = {
                "name": name or f"messenger-{channel_kind}-{session_key}",
                "lanlan_name": lanlan_name,
                "kind": SESSION_KIND_DIALOGUE,
                "preset": PRESET_OF_KIND[SESSION_KIND_DIALOGUE],
                "runtime": runtime_set or "builtin",
                "workdir": workdir,
                "session_dir": session_dir,
                "title": title,
                "duty": duty,
            }
            if session_id:
                session_values["id"] = session_id
            target_session = self._insert_session(conn, session_values)
        conn.execute(
            "INSERT INTO channel_bindings "
            "(lanlan_name, channel_kind, session_key, session_id, runtime_set, memory_policy_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (lanlan_name, channel_kind, session_key, target_session.id, runtime_set, memory_policy_json, now, now),
        )
        created = self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        assert created is not None
        return created, target_session, True

    async def get_channel_binding(
        self, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        """Return the 1:1 channel binding for ``(lanlan_name, channel_kind, session_key)``, or None."""
        return await self.run(
            lambda conn: self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        )

    def get_channel_binding_sync(
        self, lanlan_name: str, channel_kind: str, session_key: str
    ) -> ChannelBinding | None:
        """Synchronously return the 1:1 channel binding, or None."""
        return self.run_sync(
            lambda conn: self._get_channel_binding_work(conn, lanlan_name, channel_kind, session_key)
        )

    async def bind_channel_session(
        self,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        *,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
        expected_session_id: str | None = None,
    ) -> tuple[ChannelBinding, Session, bool]:
        """Atomically look up or create the 1:1 dialogue session bound to a channel."""
        return await self.run(
            lambda conn: self._bind_channel_session_work(
                conn,
                lanlan_name=lanlan_name,
                channel_kind=channel_kind,
                session_key=session_key,
                session_id=session_id,
                name=name,
                workdir=workdir,
                session_dir=session_dir,
                runtime_set=runtime_set,
                memory_policy_json=memory_policy_json,
                title=title,
                duty=duty,
                rotate=rotate,
                expected_session_id=expected_session_id,
            )
        )

    def bind_channel_session_sync(
        self,
        lanlan_name: str,
        channel_kind: str,
        session_key: str,
        *,
        session_id: str | None = None,
        name: str | None = None,
        workdir: str | None = None,
        session_dir: str | None = None,
        runtime_set: str = "builtin",
        memory_policy_json: str = "{}",
        title: str = "",
        duty: str = "",
        rotate: bool = False,
    ) -> tuple[ChannelBinding, Session, bool]:
        """Synchronously look up or create the 1:1 dialogue session bound to a channel."""
        return self.run_sync(
            lambda conn: self._bind_channel_session_work(
                conn,
                lanlan_name=lanlan_name,
                channel_kind=channel_kind,
                session_key=session_key,
                session_id=session_id,
                name=name,
                workdir=workdir,
                session_dir=session_dir,
                runtime_set=runtime_set,
                memory_policy_json=memory_policy_json,
                title=title,
                duty=duty,
                rotate=rotate,
            )
        )

    async def list_channel_bindings(
        self, *, lanlan_name: str | None = None, channel_kind: str | None = None
    ) -> list[ChannelBinding]:
        """Return persisted channel bindings, optionally filtered by character and channel kind."""
        return await self.run(
            lambda conn: self._list_channel_bindings_work(
                conn, lanlan_name=lanlan_name, channel_kind=channel_kind
            )
        )

    def list_channel_bindings_sync(
        self, *, lanlan_name: str | None = None, channel_kind: str | None = None
    ) -> list[ChannelBinding]:
        """Synchronously return persisted channel bindings."""
        return self.run_sync(
            lambda conn: self._list_channel_bindings_work(
                conn, lanlan_name=lanlan_name, channel_kind=channel_kind
            )
        )

    # -- commissions ------------------------------------------------------

    def _insert(self, conn: sqlite3.Connection, values: dict[str, Any], *, source_message_ref: str | None = None) -> Commission:
        reserved = {"usage_allowed", "usage_refused", "wind_up_left"} & set(values)
        if reserved:
            raise ValueError(f"commission usage-limit fields cannot be set on insert: {sorted(reserved)}")
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _COMMISSION_COLUMNS}
        row.update(
            id=new_commission_id(),
            user_text="",
            status="queued",
            status_reason="",
            created_at=now,
            updated_at=now,
            host_instance=self.instance,
            origin_trust_tier="T0",
            pr_delivery_requested=0,
            pr_auto_allowed=0,
            usage_refused=0,
            **{name: 0 for name in _USAGE_COLUMNS},
        )
        row.update(values)
        if row["status"] not in STATUSES:
            raise ValueError(f"unknown status {row['status']!r}")
        if row["source"] not in SOURCES:
            raise ValueError(f"unknown source {row['source']!r}")
        raw_ask_cap = row.get("ask_max_requests")
        if raw_ask_cap is not None:
            if isinstance(raw_ask_cap, bool) or not isinstance(raw_ask_cap, int) or raw_ask_cap < 1:
                raise ValueError(f"ask_max_requests must be a positive integer, got {raw_ask_cap!r}")
        tier = str(row.get("origin_trust_tier") or "T0")
        if tier not in _TRUST_TIER_RANK:
            raise ValueError(f"unknown origin_trust_tier {tier!r}")
        parent_id = row.get("parent_id")
        if parent_id:
            prow = conn.execute(
                "SELECT origin_trust_tier FROM commissions WHERE id = ?",
                (str(parent_id),),
            ).fetchone()
            if prow is not None:
                ptier = str(prow["origin_trust_tier"] or "T0")
                if _TRUST_TIER_RANK.get(ptier, 0) > _TRUST_TIER_RANK[tier]:
                    tier = ptier
        row["origin_trust_tier"] = tier
        columns = ", ".join(_COMMISSION_COLUMNS)
        marks = ", ".join("?" for _ in _COMMISSION_COLUMNS)
        conn.execute(
            f"INSERT INTO commissions ({columns}) VALUES ({marks})",
            [row[name] for name in _COMMISSION_COLUMNS],
        )
        if tier == "T2" and row.get("session_id"):
            conn.execute(
                "UPDATE sessions SET space_tainted = 1 WHERE id = ?",
                (str(row["session_id"]),),
            )
        filed = {"source": row["source"], "title": row["title"]}
        try:
            call_audit.file_source(conn, row["id"], source_message_ref, now)
        except call_audit.AuditFull:
            # Filing ordinary work can continue. Preserve why the known
            # reference was lost in the existing filing event, never its value.
            filed["audit"] = call_audit.SOURCE_NOT_RECORDED
        self._event(conn, row["id"], "created", filed)
        commission = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (row["id"],)).fetchone())
        assert commission is not None
        return commission

    async def create(
        self,
        *,
        unless: Callable[[list[Commission]], Commission | None] | None = None,
        source_message_ref: str | None = None,
        events: Iterable[tuple[str, dict[str, Any]]] = (),
        **values: Any,
    ) -> tuple[Commission, bool]:
        """File a commission. Returns ``(commission, created)``.

        ``unless`` is given the owner's active commissions and may return one
        of them; then nothing is filed and that one is returned with
        ``created`` False. Check and insert happen in one transaction, so two
        dispatches of the same request cannot both be filed. ``events`` are
        put on record with the commission in that transaction, after the
        one that says it was filed: what is to be known of it for as long
        as it is there, whatever becomes of whoever filed it.
        """
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        filed_with = [(str(kind), dict(payload)) for kind, payload in events]

        def work(conn: sqlite3.Connection) -> tuple[Commission, bool]:
            if unless is not None:
                active = self._select(conn, lanlan_name=values.get("lanlan_name"), statuses=ACTIVE_STATUSES)
                existing = unless(active)
                if existing is not None:
                    return existing, False
            made = self._insert(conn, values, source_message_ref=source_message_ref)
            for kind, payload in filed_with:
                self._event(conn, made.id, kind, payload)
            return made, True

        commission, created = await self.run(work)
        if created:
            self._notify(commission, None)
        return commission, created

    async def create_if_wanted(
        self,
        *,
        wanted: Callable[[], bool],
        cron_claim_check: tuple[str, str | None, int, Callable[[], float]] | None = None,
        source_message_ref: str | None = None,
        events: Iterable[tuple[str, dict[str, Any]]] = (),
        **values: Any,
    ) -> Commission | None:
        """File a commission only if ``wanted()`` and any active cron claim still hold inside the transaction."""
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        filed_with = [(str(kind), dict(payload)) for kind, payload in events]

        def work(conn: sqlite3.Connection) -> Commission | None:
            if not wanted():
                return None
            if cron_claim_check is not None:
                job_id, expected_token, expected_sched_rev, clock_fn = cron_claim_check
                row = conn.execute(
                    "SELECT claim_token, schedule_revision, expires_at FROM cron_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if row is None:
                    return None
                if int(row["schedule_revision"] or 0) != int(expected_sched_rev):
                    return None
                if expected_token is not None and row["claim_token"] != expected_token:
                    return None
                if row["expires_at"] is not None and float(clock_fn()) >= float(row["expires_at"]):
                    return None
            made = self._insert(conn, values, source_message_ref=source_message_ref)
            for kind, payload in filed_with:
                self._event(conn, made.id, kind, payload)
            return made

        commission = await self.run(work)
        if commission is not None:
            self._notify(commission, None)
        return commission

    async def get(self, commission_id: str) -> Commission | None:
        return await self.run(
            lambda conn: _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
        )

    async def permission_parent(self, commission_id: str) -> tuple[str | None, bool]:
        """Return the active parent link and whether this commission received another session's words."""
        row = await self.run(lambda db: db.execute(
            "SELECT c.parent_id, c.status, EXISTS (SELECT 1 FROM messages WHERE delivered_to = c.id) AS received "
            "FROM commissions c WHERE c.id = ?", (commission_id,),
        ).fetchone())
        if row is None or row["status"] not in ACTIVE_STATUSES:
            raise LookupError("the commission has ended or is unknown")
        return row["parent_id"], bool(row["received"])

    @staticmethod
    def _select(
        conn: sqlite3.Connection,
        *,
        lanlan_name: str | None = None,
        statuses: Iterable[str] | None = None,
        parent_id: str | None = None,
        session_id: str | None = None,
        updated_since: float | None = None,
        limit: int | None = None,
        oldest_first: bool = False,
    ) -> list[Commission]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if lanlan_name is not None:
            clauses.append("lanlan_name = ?")
            params.append(lanlan_name)
        if statuses is not None:
            wanted = sorted(set(statuses))
            clauses.append(f"status IN ({', '.join('?' for _ in wanted)})")
            params.extend(wanted)
        if parent_id is not None:
            clauses.append("parent_id = ?")
            params.append(parent_id)
        if updated_since is not None:
            clauses.append("updated_at >= ?")
            params.append(updated_since)
        sql = "SELECT * FROM commissions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at " + ("ASC" if oldest_first else "DESC") + ", rowid " + ("ASC" if oldest_first else "DESC")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [item for item in (_commission(row) for row in conn.execute(sql, params).fetchall()) if item]

    async def select(self, **criteria: Any) -> list[Commission]:
        """Return commissions, newest first unless ``oldest_first`` is set.

        Criteria: ``lanlan_name``, ``statuses``, ``parent_id``,
        ``session_id``, ``updated_since``, ``limit``, ``oldest_first``.
        """
        return await self.run(lambda conn: self._select(conn, **criteria))

    @staticmethod
    def _awaits_project_pr(conn: sqlite3.Connection, commission_id: str, workdir: str | None) -> bool:
        if not workdir:
            return False
        trees = conn.execute(
            "SELECT workdir FROM worktrees WHERE commission_id = ? AND pr_repository <> '' "
            "AND state IN (?, ?)",
            (commission_id, "landing", TREE_WAITING_FOR_PR),
        )
        return any(same_directory(workdir, tree["workdir"]) for tree in trees)

    async def awaits_project_pr(self, commission_id: str) -> bool:
        """Return whether GitHub delivery prevents the commission from resuming."""
        def read(conn: sqlite3.Connection) -> bool:
            current = conn.execute("SELECT workdir, status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            # A working commission can receive follow-ups during automatic inspection, which also uses "landing".
            return (
                current is not None and current["status"] in ("blocked", "failed", "queued")
                and self._awaits_project_pr(conn, commission_id, current["workdir"])
            )

        return await self.run(read)

    def _transition(
        self,
        conn: sqlite3.Connection,
        commission_id: str,
        status: str,
        reason: str,
        values: dict[str, Any],
        only_from: frozenset[str] | None = None,
        *,
        unless_waiting_in_tree: bool = False,
        reviewed_pr_tree: str | None = None,
        waiting_for_project_pr: bool = False,
    ) -> Transition:
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}")
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields a transition cannot set: {sorted(unknown)}")
        current = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
        if current is None:
            return Transition(False, None, None, "unknown commission")
        if status == current.status:
            return Transition(False, current, current.status, f"already {status}")
        if only_from is not None and current.status not in only_from:
            return Transition(False, current, current.status, f"{current.status}, not {sorted(only_from)}")
        if (
            status in ("queued", "working") and current.status in ("blocked", "failed", "queued")
            and self._awaits_project_pr(conn, commission_id, current.workdir)
        ):
            return Transition(False, current, current.status, "its project pull request is still under review")
        if unless_waiting_in_tree and current.status == "blocked":
            marks = ", ".join("?" for _ in TREE_STATES_WAITING)
            waiting = conn.execute(
                f"SELECT 1 FROM worktrees WHERE commission_id = ? AND state IN ({marks}) LIMIT 1",
                (commission_id, *sorted(TREE_STATES_WAITING)),
            ).fetchone()
            if waiting is not None or self._awaits_project_pr(conn, commission_id, current.workdir):
                return Transition(False, current, current.status, WAITS_IN_TREE_REFUSAL)
        closes_pr = False
        if reviewed_pr_tree is not None:
            tree = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (reviewed_pr_tree,)).fetchone())
            closes_pr = (
                current.status in ("blocked", "failed") and status in ("done", "cancelled")
                and tree is not None and tree.state == TREE_WAITING_FOR_PR and bool(tree.pr_url)
                and tree.commission_id == commission_id and same_directory(current.workdir, tree.workdir)
            )
            if not closes_pr:
                return Transition(False, current, current.status, "commission no longer waits for this pull request")
        waits_for_pr = waiting_for_project_pr and status == "blocked" and current.status in ("failed", "queued")
        if status not in ALLOWED_TRANSITIONS[current.status] and not (closes_pr or waits_for_pr):
            refusal = f"{current.status} cannot become {status}"
            self._event(conn, commission_id, "transition_refused", {"from": current.status, "to": status, "reason": reason})
            return Transition(False, current, current.status, refusal)

        now = self._clock()
        if (current.status in ENDED_STATUSES and current.ended_at is not None
                and current.ended_at <= now - call_audit.RETENTION):
            # Resuming it or setting a later end time must not bring expired calls back.
            call_audit.reclaim(conn, now, force=True)
        changes: dict[str, Any] = dict(values)
        changes.update(status=status, status_reason=reason, updated_at=now, host_instance=self.instance)
        if status == "working":
            if current.started_at is None:
                changes.setdefault("started_at", now)
            changes["ended_at"] = None
            # As what it is worked on from here: the preset of its session (of the one a copy was made of).
            worked_as = self._preset_of(conn, changes.get("session_id", current.session_id))
            if worked_as:
                changes["preset"] = worked_as
        if status in ENDED_STATUSES:
            changes.setdefault("ended_at", now)
        if status in ENDED_STATUSES or current.status in ENDED_STATUSES:
            # Entering an ended status closes the current round; leaving an
            # ended status opens a fresh round. Resting commissions move
            # between ``working`` and ``queued`` without touching ENDED_STATUSES,
            # so their refusal and remaining wind-up requests stay on record.
            changes["wind_up_left"] = None
            if current.parent_id is None:
                changes["usage_refused"] = 0
        if status != "waiting_user":
            changes.setdefault("pending_question", None)
        # Whatever it becomes, it no longer rests: it is taken up, or over.
        changes["resting_since"] = None
        assignments = ", ".join(f"{name} = ?" for name in changes)
        conn.execute(
            f"UPDATE commissions SET {assignments} WHERE id = ?",
            [*changes.values(), commission_id],
        )
        moved: dict[str, Any] = {"from": current.status, "to": status, "reason": reason}
        # The question it waits on: the one given with the move, or else the
        # one it has (written before, with ``update``).
        asked = changes["pending_question"] if "pending_question" in changes else current.pending_question
        if status == "waiting_user" and asked:
            # What it asks, kept with the move: the commission keeps its
            # question only while it waits, and a replay shows it after.
            # Never what it would do or with what (``question_text``).
            moved["question"], moved["question_kind"] = question_text(asked)
        self._event(conn, commission_id, "status", moved)
        if status in ENDED_STATUSES:
            # What it asked to be woken for goes with it, in the same
            # transaction: nothing wakes a commission that is over, and
            # nothing of it is left to be found by a stop that comes later.
            conn.execute(
                "UPDATE wake_requests SET status = 'void', status_reason = ? "
                "WHERE commission_id = ? AND status = 'pending'",
                (COMMISSION_OVER_REASON, commission_id),
            )
            # What the host had to tell it and had not yet handed over.
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' "
                "AND kind != 'note' AND id IN (SELECT message_id FROM wake_requests "
                "WHERE commission_id = ? AND message_id IS NOT NULL)",
                (COMMISSION_OVER_REASON, commission_id),
            )
            # (What was handed over and is not on record as taken stays as
            # it is: the session may have taken it, and say so in a moment.
            # Where it did not, it is dropped as it would be made pending
            # again: ``_unfire``.)
        session_id = changes.get("session_id", current.session_id)
        if session_id:
            # A session is as old as the last change of any commission in it,
            # and at work, or waiting for the user, when a commission in it
            # is. (That it is closed, no runtime having it open any more, is
            # written by whoever closed it.)
            stands = {"working": "running", "waiting_user": "waiting"}.get(status)
            tainted = (
                str(changes.get("origin_trust_tier", current.origin_trust_tier) or "T0") == "T2"
            )
            if tainted:
                conn.execute(
                    "UPDATE sessions SET last_active_at = ?, status = COALESCE(?, status), space_tainted = 1 WHERE id = ?",
                    (now, stands, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET last_active_at = ?, status = COALESCE(?, status) WHERE id = ?",
                    (now, stands, session_id),
                )
        if current.status == "waiting_user":
            # No longer waiting: a question of it not yet delivered is out of
            # date (answered, stopped or failed) and must not reach her now.
            conn.execute(
                "DELETE FROM outbox WHERE commission_id = ? AND kind = 'question' AND sent_at IS NULL",
                (commission_id,),
            )
        updated = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
        reached = self._level_reached(conn, updated) if status == "done" and updated is not None else None
        return Transition(True, updated, current.status, level_up=reached)

    @staticmethod
    def _preset_of(conn: sqlite3.Connection, session_id: str | None) -> str:
        """Return the preset a session works as: for a copy, that of the session it was made of; "" for none."""
        for _ in range(64):
            if not session_id:
                break
            row = conn.execute("SELECT kind, preset, forked_from FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                break
            if row["kind"] != "fork":
                return str(row["preset"] or "")
            session_id = row["forked_from"]
        return ""

    def _level_reached(self, conn: sqlite3.Connection, commission: Commission) -> dict[str, Any] | None:
        """Put on record that the commission just done brought its task agent to a level; return what was reached.

        None, with nothing written, for one that counts for no task
        agent (``growth.COUNTED``), and where the level is the one it
        had. Read and written in the transaction of the move: what
        two commissions done at once bring is each counted once.
        """
        if commission.parent_id is not None or commission.source == "session":
            return None
        agent_id = growth.read_agent_of(conn, commission.session_id)
        if agent_id is None:
            return None
        done = growth.read_done(conn, agent_id)
        level, was = growth.level_of(done), growth.level_of(done - 1)
        if level <= was:
            return None
        row = conn.execute(
            "SELECT a.session_id, s.name, s.preset, s.title FROM agents a JOIN sessions s ON s.id = a.session_id "
            "WHERE a.id = ?",
            (agent_id,),
        ).fetchone()
        if row is None:
            return None
        noted = {"level": level, "was": was, "done": done, "commission": commission.id}
        self._agent_event(conn, agent_id, commission.session_id, "level_up", noted)
        return {
            "agent_id": agent_id, "session_id": str(row["session_id"]), "name": str(row["name"]),
            "preset": str(row["preset"] or ""), "title": str(row["title"] or ""), "lang": commission.lang or "", **noted,
        }

    async def transition(
        self,
        commission_id: str,
        status: str,
        *,
        reason: str = "",
        outbox: Iterable[tuple[str, dict[str, Any]]] = (),
        only_from: Iterable[str] | None = None,
        unless_waiting_in_tree: bool = False,
        reviewed_pr_tree: str | None = None,
        keep_reviewed_pr: bool = False,
        leveled: LevelTold | None = None,
        archive_full_result: str | None = None,
        archive_artifacts: list[dict[str, Any]] | None = None,
        preserve_archive_full_result: bool = False,
        **values: Any,
    ) -> Transition:
        """Move a commission to ``status`` if ``ALLOWED_TRANSITIONS`` permits it.

        With ``only_from``, the move is also refused unless the commission is
        in one of those statuses, checked in the same transaction. With
        ``unless_waiting_in_tree``, it is also refused while the commission
        is stuck (``blocked``) and a git worktree of its waits for the user
        to have it landed (``TREE_STATES_WAITING``), checked in the same
        transaction: a worktree that comes to wait a moment before cannot be
        missed. Only while it is stuck: one taken up again (queued, or at
        work) keeps its worktree on record as it was left until it is at
        work in it, and does not wait for the user. Neither refusal is
        noted as an event.

        With ``reviewed_pr_tree``, the move settles only a blocked or failed commission
        whose own worktree still awaits the pull request's outcome.
        ``keep_reviewed_pr`` transfers that worktree to the user in the same
        transaction as the commission's settlement.

        This is the only way a status changes. A refused move changes nothing
        and is recorded as a ``transition_refused`` event; in particular a
        cancelled commission stays cancelled. ``values`` are further columns
        written together with an accepted move.

        ``outbox`` holds ``(kind, payload)`` reports for the main server. They
        are stored in the same transaction as an accepted move, and not at all
        when the move is refused, so a commission never ends without the
        report that says so, nor is a report left for a move that did not
        happen. Their row ids are in ``Transition.outbox_ids``.

        ``leveled`` is given each of them, with what was reached, where
        the move brought the commission's task agent to a level
        (``Transition.level_up``), and returns the payload to store:
        whether a level is reached is known only in this transaction.
        It runs on the ledger's thread. Should it raise, the reports
        are stored as they were given: the move stands either way.

        ``archive_full_result`` and ``archive_artifacts``, when given, are
        written into ``commission_archives`` in the same transaction as an
        accepted move and skipped if the move is refused.
        """
        reports = [(kind, dict(payload)) for kind, payload in outbox]
        sources = None if only_from is None else frozenset(only_from)

        def work(conn: sqlite3.Connection) -> Transition:
            moved = self._transition(
                conn, commission_id, status, reason, values, sources,
                unless_waiting_in_tree=unless_waiting_in_tree, reviewed_pr_tree=reviewed_pr_tree,
            )
            if not moved.applied:
                return moved
            if reviewed_pr_tree is not None and keep_reviewed_pr:
                conn.execute(
                    "UPDATE worktrees SET state = 'kept', reason = '', conflicts = '[]', updated_at = ? WHERE id = ?",
                    (self._clock(), reviewed_pr_tree),
                )
            if archive_full_result is not None or archive_artifacts is not None:
                self._save_archive_full_result_conn(
                    conn,
                    commission_id,
                    full_result=archive_full_result,
                    artifacts=archive_artifacts,
                    preserve_existing_full_result=preserve_archive_full_result,
                    prepend_to_existing_full_result=reviewed_pr_tree is not None,
                )
            if not reports:
                return moved
            stored = reports
            if moved.level_up is not None and leveled is not None:
                try:
                    stored = [(kind, leveled(kind, payload, moved.level_up)) for kind, payload in reports]
                except Exception:  # noqa: BLE001 - a sentence about a level never costs the move and its report
                    # (Raised here it would take the whole transaction back: the commission would
                    # stay at work with nothing reported.)
                    logger.warning("telling of the level commission %s brought failed", commission_id, exc_info=True)
                    stored = reports
            ids = tuple(self._outbox_insert(conn, commission_id, kind, payload) for kind, payload in stored)
            return replace(moved, outbox_ids=ids)

        result = await self.run(work)
        if result.applied:
            self._notify(result.commission, result.previous)
        return result

    async def update(self, commission_id: str, **values: Any) -> Commission | None:
        """Write columns other than the status."""
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields that cannot be updated: {sorted(unknown)}")

        return await self.run(lambda conn: self._write(conn, commission_id, values))

    def _write(self, conn: sqlite3.Connection, commission_id: str, values: dict[str, Any]) -> Commission | None:
        """Write these columns (none of them the status) and return the commission; None for an unknown one."""
        if values:
            propagate_taint_to: str | None = None
            if "session_id" in values and values["session_id"]:
                prev = conn.execute(
                    "SELECT session_id, status, origin_trust_tier FROM commissions WHERE id = ?",
                    (commission_id,),
                ).fetchone()
                new_sid = str(values["session_id"])
                if prev is not None and str(prev["origin_trust_tier"] or "T0") == "T2":
                    propagate_taint_to = new_sid
                if prev is not None and prev["session_id"] and str(prev["session_id"]) != new_sid:
                    old_sid = str(prev["session_id"])
                    old_srow = conn.execute(
                        "SELECT kind, forked_from FROM sessions WHERE id = ?",
                        (old_sid,),
                    ).fetchone()
                    if old_srow is not None and old_srow["kind"] == "fork" and old_srow["forked_from"] == new_sid:
                        had_copy = (
                            prev["status"] != "queued"
                            or conn.execute(
                                "SELECT 1 FROM events WHERE commission_id = ? "
                                "AND type IN ('carried_on_in_copy', 'handed_back', 'back_from_copy') LIMIT 1",
                                (commission_id,),
                            ).fetchone()
                            is not None
                        )
                        if had_copy and self._session_is_tainted_conn(conn, old_sid):
                            propagate_taint_to = new_sid
            changes = {**values, "updated_at": self._clock()}
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(
                f"UPDATE commissions SET {assignments} WHERE id = ?",
                [*changes.values(), commission_id],
            )
            if propagate_taint_to is not None:
                conn.execute(
                    "UPDATE sessions SET space_tainted = 1 WHERE id = ?",
                    (propagate_taint_to,),
                )
        return _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())

    async def file_under_project(self, commission_id: str, project: str, **values: Any) -> Commission | None:
        """Put a commission filed with no project under one, and note it, in one transaction.

        Noted as an event of its own (``filed_under_project``): whoever
        read what happened in the project and passed over its filing, as
        it was no project's then, finds this after where it read up to.
        Both are on record, or neither. ``values`` are other columns
        written with it (its working directory; the session and the
        commission it goes on with). Once only: a commission that is a
        project's already keeps it, and only ``values`` are written. None
        for an unknown commission.
        """
        unknown = set(values) - _UPDATABLE
        if unknown:
            raise ValueError(f"fields that cannot be written with the project: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> Commission | None:
            current = _commission(conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone())
            if current is None:
                return None
            if current.project is not None:
                return self._write(conn, commission_id, values)
            filed = self._write(conn, commission_id, {**values, "project": project})
            self._event(conn, commission_id, "filed_under_project", {"project": project})
            return filed

        return await self.run(work)

    # -- sessions ---------------------------------------------------------

    @staticmethod
    def _free_name(conn: sqlite3.Connection, lanlan_name: str, wanted: Any) -> str:
        """Return ``wanted`` as a session name no other session of the character has: numbered when it is taken."""
        base = " ".join(str(wanted or "").split()) or "session"
        name, number = base, 1
        while conn.execute(
            "SELECT 1 FROM sessions WHERE lanlan_name = ? AND name = ?", (lanlan_name, name)
        ).fetchone():
            number += 1
            name = f"{base}-{number}"
        return name

    def _insert_session(self, conn: sqlite3.Connection, values: dict[str, Any]) -> Session:
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _SESSION_COLUMNS}
        row.update(id=new_session_id(), kind="single", status="closed", created_at=now, last_active_at=now)
        row.update({name: 0 for name in (*_USAGE_COLUMNS, "context_tokens")})
        row.update({name: "" for name in ("preset", *_CARD_COLUMNS, *_MODEL_TEXT_COLUMNS)})
        row["model_free"] = 0
        row["seat"] = ""
        row["preset_told"] = ""
        row["model_was"] = ""
        row["space_tainted"] = 0
        row["agent_id"] = None
        row["forked_event_rowid"] = None
        row["model_set"] = ""
        row["adhoc"] = 0
        row.update(values)
        if row.get("forked_from"):
            if row.get("forked_event_rowid") is None:
                max_ev = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()
                row["forked_event_rowid"] = int(max_ev[0]) if max_ev is not None else 0
            if not row.get("space_tainted") and self._session_is_tainted_conn(conn, str(row["forked_from"])):
                row["space_tainted"] = 1
        row["space_tainted"] = 1 if row.get("space_tainted") else 0
        row["adhoc"] = 1 if row.get("adhoc") else 0
        if row["seat"] not in SEATS:
            raise ValueError(f"unknown seat of a session {row['seat']!r}")
        if row["status"] not in SESSION_STATUSES:
            raise ValueError(f"unknown session status {row['status']!r}")
        if row["kind"] not in SESSION_KINDS:
            raise ValueError(f"unknown session kind {row['kind']!r}")
        if not row["lanlan_name"]:
            raise ValueError("a session belongs to a character")
        # Every session has a preset: its kind's, unless one is named.
        preset = row["preset"] or PRESET_OF_KIND[row["kind"]]
        if not isinstance(preset, str) or preset != preset.strip() or len(preset) > _PRESET_NAME_MAX:
            raise ValueError(f"a preset is named by a short word, not {preset!r}")
        row["preset"] = preset
        for name in CARD_FIELDS:
            row[name] = _card_line(name, row[name])
            by = _card_author(name, row[f"{name}_by"]) if row[f"{name}_by"] else ""
            # Written by whoever makes the session, unless it says who did.
            row[f"{name}_by"] = (by or "creator") if row[name] else _author_of_nothing(by)
        row["name"] = self._free_name(conn, row["lanlan_name"], row["name"])
        if row["kind"] not in AGENT_KINDS:
            row["agent_id"] = None
        elif not row["agent_id"]:
            # A task agent's own session that is given none is that of a new one, of its id
            # and name: made with it, or not at all.
            row["agent_id"] = row["id"]
            conn.execute(
                "INSERT INTO agents (id, lanlan_name, name, session_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (row["id"], row["lanlan_name"], row["name"], row["id"], row["created_at"]),
            )
        columns = ", ".join(_SESSION_COLUMNS)
        marks = ", ".join("?" for _ in _SESSION_COLUMNS)
        conn.execute(f"INSERT INTO sessions ({columns}) VALUES ({marks})", [row[name] for name in _SESSION_COLUMNS])
        session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (row["id"],)).fetchone())
        assert session is not None
        return session

    async def create_session(self, **values: Any) -> Session:
        """Make a session. ``name`` is what it is to be called; a name that is taken gets a number.

        ``values`` are columns of ``Session``. Of its card: ``preset``
        (its kind's when left out, ``PRESET_OF_KIND``), ``title``, ``duty``
        and ``summary``, each cut to its cap, and ``title_by``, ``duty_by``
        and ``summary_by`` (``CARD_AUTHORS``), which say who wrote the line
        and are ``"creator"`` for a line given without one. A line the
        user wrote (``"user"``) is not written over by a review or by the
        session later (``write_card``), also one the user left empty.
        """
        # (Which task agent it is a session of is not for a caller to say: one of a kind that
        # has one is made with its own, and only a recall gives one a session more.)
        unknown = set(values) - _SESSION_GIVEN
        if unknown:
            raise ValueError(f"unknown session fields: {sorted(unknown)}")
        return await self.run(lambda conn: self._insert_session(conn, values))

    async def get_session(self, session_id: str | None) -> Session | None:
        if not session_id:
            return None
        return await self.run(
            lambda conn: _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
        )

    async def get_sessions(self, session_ids: Iterable[str]) -> dict[str, Session]:
        """Return the sessions of these ids that are on record, by id; read at once, for a page that lists many."""
        wanted = sorted({str(item) for item in session_ids if item})

        def read(conn: sqlite3.Connection) -> dict[str, Session]:
            found: dict[str, Session] = {}
            # As many at a time as one statement takes, with room to spare.
            for start in range(0, len(wanted), 500):
                part = wanted[start : start + 500]
                marks = ", ".join("?" for _ in part)
                for row in conn.execute(f"SELECT * FROM sessions WHERE id IN ({marks})", part).fetchall():
                    session = _session(row)
                    if session is not None:
                        found[session.id] = session
            return found

        if not wanted:
            return {}
        return await self.run(read)

    async def usage_in_hand(
        self, session_id: str
    ) -> tuple[Session, Commission | None, Commission | None, UsageStanding | None] | None:
        """Return a session, the commission it has in hand, its latest, and what the work in hand used; one read.

        ``(session, held, latest, standing)``; None for an unknown session.
        ``held`` is the one a board shows it at (``board_rows``): of those
        under way in it (``UNDER_WAY_STATUSES``), one at work or waiting for
        the user before one that rests, and that before one that waits for
        its turn; the oldest of several. None when nothing is under way.
        ``latest`` is ``held``, or else the commission worked on in it last.
        ``standing`` is ``usage_standing`` of ``held``. All in one
        transaction: what it has in hand and what that used are of one moment.
        """

        def turn(item: Commission) -> int:
            if item.status == "queued":
                return 2
            return 1 if item.resting else 0

        def work(
            conn: sqlite3.Connection,
        ) -> tuple[Session, Commission | None, Commission | None, UsageStanding | None] | None:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None
            under_way = self._select(conn, session_id=session_id, statuses=tuple(UNDER_WAY_STATUSES), oldest_first=True)
            held = min(under_way, key=turn) if under_way else None
            latest = held
            if latest is None:
                last = self._select(conn, session_id=session_id, limit=1)
                latest = last[0] if last else None
            standing = None
            if held is not None:
                root = _commission(self._root(conn, held.id))
                if root is not None:
                    standing = UsageStanding(
                        root.id,
                        root.tokens,
                        root.usage_allowed,
                        bool(root.usage_refused),
                        held.wind_up_left,
                    )
            return session, held, latest, standing

        return await self.run(work)

    async def project_session(self, lanlan_name: str, project: str, **values: Any) -> tuple[Session, bool]:
        """Return the leader of a project for one character, made now when there is none; and whether it was.

        One the user dismissed is none (``_LEADER_OF``): another is made
        beside it, under a name of its own, and the dismissed one is not
        recalled while that one leads (``recall_agent``).

        A project has one leader for each character at most, to which the
        commissions filed under it come one after the other. Looking and
        making are one transaction, so two commissions of a project that
        are handed over at the same time get the same one. ``values`` are
        for the session that is made.
        """
        # (Not which task agent it is a session of: a leader that is made is its own, as in ``create_session``.)
        unknown = set(values) - _SESSION_GIVEN
        if unknown:
            raise ValueError(f"unknown session fields: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session, bool]:
            found = _session(
                conn.execute(
                    _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                    (lanlan_name, project),
                ).fetchone()
            )
            if found is not None:
                return found, False
            made = {"name": project, **values, "lanlan_name": lanlan_name, "project": project, "kind": "project"}
            return self._insert_session(conn, made), True

        return await self.run(work)

    async def lead_session(self, lanlan_name: str, project: str | None) -> Session | None:
        """Return the leader of a project for one character (``project_session``); None when it has none. Makes none."""
        return await self.run(
            lambda conn: _session(
                conn.execute(
                    _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                    (lanlan_name, project),
                ).fetchone()
            )
        )

    async def leader_dismissed(self, lanlan_name: str, project: str) -> bool:
        """Whether a project has a leader, for one character, that the user dismissed and did not recall.

        Its session of that kind whose task agent works in it and was
        dismissed. (One that leads again, or another that leads by now,
        is found by ``lead_session``; whoever asks this found none.)
        """
        return await self.run(
            lambda conn: conn.execute(
                "SELECT 1 FROM sessions s JOIN agents a ON a.id = s.agent_id WHERE s.lanlan_name = ? AND s.project = ? "
                "AND s.kind = 'project' AND a.session_id = s.id AND a.dismissed_at IS NOT NULL LIMIT 1",
                (lanlan_name, project),
            ).fetchone()
            is not None
        )

    async def staffing_declined(self, lanlan_name: str, project: str, action: str, *, since: float, member: str = "") -> bool:
        """Whether the user declined a change to who works on a project since ``since`` (``staffing`` events).

        ``action`` is what was asked (``leader``, ``merge``, ...) and
        ``member`` whom it was about, where it was about one. On record
        with the commission the question was asked under, of the same
        character; which project it was about is in the event itself
        (the commission may be filed under it only later, or not at all).
        """

        def work(conn: sqlite3.Connection) -> bool:
            rows = conn.execute(
                "SELECT e.payload FROM events e JOIN commissions c ON c.id = e.commission_id "
                "WHERE e.type = 'staffing' AND e.ts >= ? AND c.lanlan_name = ? ORDER BY e.ts DESC",
                (since, lanlan_name),
            ).fetchall()
            for row in rows:
                said = _load(row["payload"])
                if (
                    said.get("outcome") == "declined"
                    and said.get("action") == action
                    and said.get("project") == project
                    and str(said.get("member") or "") == member
                ):
                    return True
            return False

        return await self.run(work)

    async def staffing_asked(
        self, lanlan_name: str, project: str | None, *, since: float, commission_id: str = "", action: str = ""
    ) -> int:
        """Return how many changes to who works on a project its task agents put to the user since ``since``.

        Those a task agent proposed (``by`` ``session``), allowed or
        declined (``staffing`` events). Of ``commission_id`` alone when
        one is given, and of one ``action`` when one is.
        """

        def work(conn: sqlite3.Connection) -> int:
            where, params = "e.type = 'staffing' AND e.ts >= ? AND c.lanlan_name = ?", [since, lanlan_name]
            if commission_id:
                where += " AND e.commission_id = ?"
                params.append(commission_id)
            rows = conn.execute(
                f"SELECT e.payload FROM events e JOIN commissions c ON c.id = e.commission_id WHERE {where}", params
            ).fetchall()
            found = 0
            for row in rows:
                said = _load(row["payload"])
                if said.get("by") != "session" or said.get("project") != project:
                    continue
                if action and said.get("action") != action:
                    continue
                found += 1
            return found

        return await self.run(work)

    async def leaders(self, lanlan_name: str) -> dict[str, str]:
        """Return the leader of every project that has one for one character: its session's id, by project.

        All of them, however long ago one was in use: a leader is not
        shelved for being out of use (``session_alive``). Not one the
        user dismissed. The one ``lead_session`` returns, for each project.
        """

        def read(conn: sqlite3.Connection) -> dict[str, str]:
            found: dict[str, str] = {}
            for row in conn.execute(
                "SELECT s.id, s.project FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
                f"WHERE s.lanlan_name = ? AND s.kind = 'project' AND s.project IS NOT NULL AND {_IN_POST} "
                "ORDER BY s.created_at DESC, s.rowid DESC",
                (lanlan_name,),
            ).fetchall():
                found.setdefault(str(row["project"]), str(row["id"]))
            return found

        return await self.run(read)

    async def settled_slots(self) -> list[tuple[str, str, str]]:
        """Return what sessions were settled on (``role_models.py``): slot, ident and tier, the latest first, each once.

        All of them: they are the few slots of the model panel, whatever
        the number of sessions.
        """
        return await self.run(
            lambda conn: [
                (str(row["model_slot"]), str(row["model_ident"]), str(row["model_tier"]))
                for row in conn.execute(
                    "SELECT model_slot, model_ident, model_tier, MAX(last_active_at) AS last FROM sessions "
                    "WHERE model_slot != '' AND model_ident != '' "
                    "GROUP BY model_slot, model_ident, model_tier ORDER BY last DESC"
                ).fetchall()
            ]
        )

    @staticmethod
    def _set_session(conn: sqlite3.Connection, commission_id: str, session_id: str) -> None:
        """Write which session a commission is worked on in; nothing else of the commission changes."""
        conn.execute("UPDATE commissions SET session_id = ? WHERE id = ?", (session_id, commission_id))
        crow = conn.execute(
            "SELECT origin_trust_tier FROM commissions WHERE id = ?",
            (commission_id,),
        ).fetchone()
        if crow is not None and str(crow["origin_trust_tier"] or "T0") == "T2":
            conn.execute("UPDATE sessions SET space_tainted = 1 WHERE id = ?", (session_id,))

    async def give_session(
        self,
        commission_id: str,
        *,
        kind: str,
        name: Any,
        parent_id: str | None = None,
        preset: str | None = None,
        duty: Any = None,
        seat: str | None = None,
    ) -> tuple[Commission, Session]:
        """Give a commission the session it is worked on in, and return both.

        ``preset``, ``duty`` (what it takes, the first line of its card,
        put down as written by whoever made it) and ``seat`` are for a
        session that is made here; one that is there already keeps its own.

        One that has a session keeps it. Otherwise, for ``kind``
        ``"project"``, it gets the session of its project for its
        character (``project_session``), and for the other kinds a session
        of its own. A session that is made here takes the commission's id
        as its own, as every session did when a commission and its session
        were one, so its directory is named as it always was. All in one
        transaction: asked twice at the same time, a commission gets one
        session, and two commissions of a project the same one.
        """
        if kind not in SESSION_KINDS:
            raise ValueError(f"unknown session kind {kind!r}")

        def work(conn: sqlite3.Connection) -> tuple[Commission, Session]:
            commission = _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
            if commission is None:
                raise ValueError(f"unknown commission {commission_id!r}")
            session = None
            if commission.session_id:
                session = _session(
                    conn.execute("SELECT * FROM sessions WHERE id = ?", (commission.session_id,)).fetchone()
                )
            if session is None and kind == "project" and commission.project:
                session = _session(
                    conn.execute(
                        _LEADER_OF + "ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1",
                        (commission.lanlan_name, commission.project),
                    ).fetchone()
                )
            if session is None:
                # One of that id is there already when the commission lost
                # its session id without losing its session.
                session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (commission_id,)).fetchone())
            if session is None:
                session = self._insert_session(
                    conn,
                    {
                        "id": commission_id,
                        "name": name,
                        "lanlan_name": commission.lanlan_name,
                        "kind": kind,
                        "project": commission.project,
                        "parent_id": parent_id,
                        "preset": preset or "",
                        "duty": duty or "",
                        "seat": seat or "",
                    },
                )
            if commission.session_id != session.id:
                self._set_session(conn, commission_id, session.id)
                commission = _commission(
                    conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
                )
                assert commission is not None
            return commission, session

        return await self.run(work)

    async def members(self, lanlan_name: str, project: str) -> list[Session]:
        """Return the members of a project for one character (kind ``line``), the one last in use first."""
        return await self.run(
            lambda conn: [
                item
                for item in (
                    _session(row)
                    for row in conn.execute(
                        "SELECT * FROM sessions WHERE lanlan_name = ? AND project = ? AND kind = 'line' "
                        "ORDER BY last_active_at DESC, rowid DESC",
                        (lanlan_name, project),
                    ).fetchall()
                )
                if item is not None
            ]
        )

    async def member_name(self, lanlan_name: str, project: str, wanted: str) -> str:
        """Return a name for a new member of a project that none of its members has: ``wanted``, or that with a number.

        A leader names the member it hands a commission to, and reads the
        names in what it is told of the project: two of one name could
        not be told apart there. (Members that were sessions of their
        own before keep the names they had.)
        """
        taken = {member.name for member in await self.members(lanlan_name, project)}
        name, number = wanted, 1
        while name in taken:
            number += 1
            name = f"{wanted} {number}"
        return name

    async def came_up(self, session_ids: Iterable[str], *, skip: str = "") -> dict[str, int]:
        """Return how often the matter of each of these sessions came up: by session, those with none left out.

        The commissions of hers that are over in it and were filed as new
        or as the same job once more (``relation``; one filed before
        there was such a thing counts as new unless it followed another
        up, ``continues``), whatever came between:
        counted over all of them, not over the few latest that are read
        for what a session is about. ``skip`` is a commission left out
        (the one being placed).
        """
        wanted = [str(item) for item in session_ids]
        if not wanted:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, int]:
            marks = ",".join("?" for _ in wanted)
            rows = conn.execute(
                "SELECT session_id, COUNT(*) AS times FROM commissions "
                f"WHERE session_id IN ({marks}) AND parent_id IS NULL AND id != ? "
                "AND status IN ('done', 'blocked', 'failed') "
                "AND (relation IN ('new', 'recurrence') OR ((relation IS NULL OR relation = '') "
                "AND (continues IS NULL OR continues = ''))) GROUP BY session_id",
                (*wanted, skip),
            ).fetchall()
            return {str(row["session_id"]): int(row["times"]) for row in rows}

        return await self.run(work)

    async def under_way_in(self, session_ids: Iterable[str], *, skip: str = "") -> set[str]:
        """Return those of these sessions in which a commission of hers is under way, however long ago it was filed.

        Asked of all their commissions, as ``session_alive`` asks: the
        few latest that are read for what a session is about may all be
        over while an earlier one still waits. ``skip`` is a commission
        left out (the one being placed).
        """
        wanted = [str(item) for item in session_ids]
        if not wanted:
            return set()

        def work(conn: sqlite3.Connection) -> set[str]:
            marks = ",".join("?" for _ in wanted)
            states = ",".join("?" for _ in UNDER_WAY_STATUSES)
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM commissions "
                f"WHERE session_id IN ({marks}) AND parent_id IS NULL AND id != ? AND status IN ({states})",
                (*wanted, skip, *UNDER_WAY_STATUSES),
            ).fetchall()
            return {str(row["session_id"]) for row in rows}

        return await self.run(work)

    async def adopt(self, session_ids: Iterable[str], project: str) -> list[Session]:
        """Make sessions of one commission (kind ``single``) members of a project; returns those that were.

        Where each works, what was said in it and its card stay as they
        are: only whose it is changes, and one that has a directory is
        put down as working in its own (``seat``), which stays when the
        project is given another. Its commissions that belong to no
        project are the project's with it, so that one of them taken up
        again, or followed up, is told the project's rules. One that is a
        project's already, or is no session of one commission, is left
        alone. One transaction: all of them, or none.
        """
        from nekopower.host.paths import DEFAULT_PROJECT

        wanted = [str(item) for item in session_ids]

        def work(conn: sqlite3.Connection) -> list[Session]:
            made: list[Session] = []
            for session_id in wanted:
                done = conn.execute(
                    "UPDATE sessions SET kind = 'line', project = ?, "
                    "seat = CASE WHEN workdir IS NULL OR workdir = '' THEN seat ELSE 'own' END "
                    "WHERE id = ? AND kind = 'single' AND (project IS NULL OR project = '' OR project = ?)",
                    (project, session_id, DEFAULT_PROJECT),
                )
                if done.rowcount:
                    theirs = [
                        str(row["id"])
                        for row in conn.execute(
                            "SELECT id FROM commissions WHERE session_id = ? "
                            "AND (project IS NULL OR project = '' OR project = ?)",
                            (session_id, DEFAULT_PROJECT),
                        ).fetchall()
                    ]
                    conn.execute(
                        "UPDATE commissions SET project = ? WHERE session_id = ? "
                        "AND (project IS NULL OR project = '' OR project = ?)",
                        (project, session_id, DEFAULT_PROJECT),
                    )
                    for commission_id in theirs:
                        # Noted with each, as where one is filed under a project: whoever read
                        # what happened and passed over it finds this after where it read up to.
                        self._event(conn, commission_id, "filed_under_project", {"project": project})
                    found = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
                    if found is not None:
                        made.append(found)
            return made

        return await self.run(work)

    async def handed_work(self, session_id: str, *, limit: int) -> list[tuple[Commission, int]]:
        """Return the commissions a leader handed over, or that went to a member beside it, that are over and that it was not told of yet, the most recent first.

        Each with which ending this is: the number of the event that
        wrote its status last, which is what ``told_to_leader`` says it
        told of (``ending``).

        Done, stuck, failed or stopped by the user, with what came of
        them. One the leader was told of has a ``told_to_leader`` event: a
        name of its own, so that one a copy of the member's session then
        worked on, of which that session was told (``told_to_session``,
        ``forked_work``), is still one the leader is to hear of. Told of
        how it ended: the event says which ending it told of, by that
        event's number and not by a time (two endings may bear the same
        time, and a clock may be set back), and one that got stuck, was
        taken up again and ended anew is told once more, also where it
        ended anew between the leader being told and that being put on
        record. All it handed
        over are looked through, the latest first, until ``limit`` are
        found: however many it was told of since, an earlier one it was
        not told of is still found.
        """

        def work(conn: sqlite3.Connection) -> list[tuple[Commission, int]]:
            rows = conn.execute(
                "SELECT commissions.*, (SELECT payload FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'told_to_leader' ORDER BY seq DESC LIMIT 1) AS told_of, "
                "(SELECT COALESCE(MAX(seq), 0) FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'status') AS ending FROM commissions "
                "WHERE (handed_by = ? OR beside_leader = ?) AND status IN ('done', 'blocked', 'failed', 'cancelled') "
                "ORDER BY updated_at DESC",
                (session_id, session_id),
            )
            found: list[tuple[Commission, int]] = []
            for row in rows:
                item = _commission(row)
                if item is None:
                    continue
                ending = int(row["ending"])
                if row["told_of"] is not None:
                    of = _load(row["told_of"]).get("ending")
                    # (One that says no ending told of it as it stood when it was written.)
                    if not isinstance(of, int) or of >= ending:
                        continue
                found.append((item, ending))
                if len(found) >= limit:
                    break
            return found

        return await self.run(work)

    async def move_project(
        self, project: str, workdir: str, *, moves: Callable[[str, str | None], bool] | None = None
    ) -> dict[str, str | None] | None:
        """Write where a project's own sessions work, unless something is under way in it.

        Returns where each of them worked before (by session), for
        putting it back with ``restore_project``; None when nothing was
        written because something is under way.

        Looked at and written in one transaction, for the sessions of
        every character: a commission that begins a moment later finds
        the new directory, and one that began a moment earlier keeps
        the directory from being changed under it. Under way: a
        session of the project open with a run, waiting or being
        summed up, or a commission of it queued, at work or waiting.
        The sessions task agents started, and copies, work where they
        were sent and are left as they are. The project's leader moves
        with it. A member does when ``moves`` says so, given its id and
        where it works: one that works where the project did does, one
        that was a session of its own before it became the project's
        keeps its directory (``NekoPowerHost`` tells which is which; one
        on record as such, ``seat`` ``own``, is never asked about).
        Without ``moves`` no member is moved. Under way as well: a git
        worktree of the project that holds work not landed in its
        directory yet (``TREE_STATES_PENDING``): it is landed where it
        was made from.
        """

        def work(conn: sqlite3.Connection) -> dict[str, str | None] | None:
            rows = conn.execute(
                "SELECT id, kind, status, workdir, seat FROM sessions WHERE project = ?", (project,)
            ).fetchall()
            if any(row["status"] in ("running", "waiting", "compacting") for row in rows):
                return None
            if self._trees_pending(conn, project):
                return None
            ids = [row["id"] for row in rows]
            theirs = f" OR session_id IN ({', '.join('?' for _ in ids)})" if ids else ""
            under_way = conn.execute(
                "SELECT 1 FROM commissions WHERE status IN ('queued', 'working', 'waiting_user') "
                f"AND (project = ?{theirs}) LIMIT 1",
                (project, *ids),
            ).fetchone()
            if under_way is not None:
                return None
            moved = [
                row
                for row in rows
                if row["kind"] == "project"
                or (
                    row["kind"] == "line"
                    and row["seat"] != "own"
                    and moves is not None
                    and moves(row["id"], row["workdir"])
                )
            ]
            for row in moved:
                conn.execute("UPDATE sessions SET workdir = ? WHERE id = ?", (workdir, row["id"]))
            return {row["id"]: row["workdir"] for row in moved}

        return await self.run(work)

    async def restore_project(self, before: dict[str, str | None], workdir: str) -> tuple[str, ...]:
        """Put back where sessions worked, as ``move_project`` returned it; returns the sessions left as they are.

        Only those that still say ``workdir``, and not one in which
        something began since: it began in ``workdir`` and goes on
        there. Looked at and written in one transaction, as in
        ``move_project``.
        """

        def work(conn: sqlite3.Connection) -> tuple[str, ...]:
            left: list[str] = []
            for session_id, was in before.items():
                row = conn.execute(
                    "SELECT status FROM sessions WHERE id = ? AND workdir = ?", (session_id, workdir)
                ).fetchone()
                if row is None:
                    continue
                under_way = row["status"] in ("running", "waiting", "compacting") or conn.execute(
                    "SELECT 1 FROM commissions WHERE session_id = ? "
                    "AND status IN ('queued', 'working', 'waiting_user') LIMIT 1",
                    (session_id,),
                ).fetchone() is not None
                if under_way:
                    left.append(session_id)
                    continue
                conn.execute("UPDATE sessions SET workdir = ? WHERE id = ?", (was, session_id))
            return tuple(left)

        return await self.run(work)

    async def update_session(self, session_id: str, **values: Any) -> Session | None:
        """Write columns of a session; ``active=True`` also notes that it was in use just now."""
        touched = bool(values.pop("active", False))
        unknown = set(values) - _SESSION_UPDATABLE
        if unknown:
            raise ValueError(f"session fields that cannot be updated: {sorted(unknown)}")
        if "status" in values and values["status"] not in SESSION_STATUSES:
            raise ValueError(f"unknown session status {values['status']!r}")
        if "seat" in values and values["seat"] not in SEATS:
            raise ValueError(f"unknown seat of a session {values['seat']!r}")

        def work(conn: sqlite3.Connection) -> Session | None:
            changes = dict(values)
            if touched:
                changes["last_active_at"] = self._clock()
            if "name" in changes:
                current = conn.execute("SELECT lanlan_name, name FROM sessions WHERE id = ?", (session_id,)).fetchone()
                if current is not None and current["name"] != changes["name"]:
                    changes["name"] = self._free_name(conn, current["lanlan_name"], changes["name"])
            if changes:
                assignments = ", ".join(f"{name} = ?" for name in changes)
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            return _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())

        return await self.run(work)

    async def note_project(self, session_id: str, project: str | None) -> None:
        """Write the project a session works for, where it has none of its own on record.

        For whoever read the session a while before it writes (a start):
        a session of one commission may have been made a project's
        member in between (``adopt``), and what was read before that is
        not written over it. Looked at and written in one statement.
        """
        from nekopower.host.paths import DEFAULT_PROJECT

        if not project:
            return
        await self.run(
            lambda conn: conn.execute(
                "UPDATE sessions SET project = ? WHERE id = ? AND (project IS NULL OR project = '' OR project = ?)",
                (project, session_id, DEFAULT_PROJECT),
            )
        )

    # -- git worktrees ----------------------------------------------------

    @staticmethod
    def _trees_pending(conn: sqlite3.Connection, project: str) -> bool:
        """Whether a project has a git worktree that holds work not landed in its directory yet."""
        marks = ", ".join("?" for _ in TREE_STATES_PENDING)
        return (
            conn.execute(
                f"SELECT 1 FROM worktrees WHERE project = ? AND state IN ({marks}) LIMIT 1",
                (project, *sorted(TREE_STATES_PENDING)),
            ).fetchone()
            is not None
        )

    async def trees_pending(self, project: str) -> bool:
        """Whether a project has a git worktree that holds work not landed in its directory yet (``TREE_STATES_PENDING``)."""
        return await self.run(lambda conn: self._trees_pending(conn, project))

    async def add_tree(self, *, seat: str | None = None, **values: Any) -> Tree:
        """Put a git worktree on record and return its row; raises for one whose id is on record already.

        ``values`` are columns of ``Tree``; ``id``, ``project_dir``,
        ``path`` and ``workdir`` are needed, the state is ``making``
        unless one is given. With ``seat``, only for a session that
        still has that seat (``SeatChanged`` otherwise), looked at in the
        transaction that writes the row: whoever makes a worktree for a
        session read its seat a while before, and a session given a
        preset that cannot change files meanwhile (``change_preset``,
        which looks for its worktrees in a transaction of its own) is
        to have none made after that.
        """
        unknown = set(values) - set(_TREE_COLUMNS)
        if unknown:
            raise ValueError(f"unknown worktree fields: {sorted(unknown)}")
        for needed in ("id", "project_dir", "path", "workdir"):
            if not values.get(needed):
                raise ValueError(f"a worktree on record has its {needed}")

        def work(conn: sqlite3.Connection) -> Tree:
            now = self._clock()
            row: dict[str, Any] = {
                "session_id": None, "commission_id": None, "lanlan_name": "", "project": None, "repo_root": "",
                "token": "",
                "state": "making", "rounds": 0, "checks": 0, "conflicts": (), "reason": "",
                "created_at": now, "updated_at": now,
                "pr_remote": "", "pr_base_branch": "", "pr_repository": "", "pr_url": "", "pr_optional": 0,
                "pr_auto_repair": 0, "pr_last_auto_repair_head": "",
            }
            row.update(values)
            if row["state"] not in TREE_STATES:
                raise ValueError(f"unknown state of a worktree {row['state']!r}")
            if seat is not None:
                # (One that is not on record has no seat to have lost.)
                whose = conn.execute("SELECT seat FROM sessions WHERE id = ?", (row["session_id"],)).fetchone()
                if whose is not None and whose["seat"] != seat:
                    raise SeatChanged(f"the session a worktree is made for has no longer the seat {seat!r}")
            row["conflicts"] = json.dumps([str(item) for item in row["conflicts"]], ensure_ascii=False)
            columns = ", ".join(_TREE_COLUMNS)
            marks = ", ".join("?" for _ in _TREE_COLUMNS)
            try:
                conn.execute(f"INSERT INTO worktrees ({columns}) VALUES ({marks})", [row[name] for name in _TREE_COLUMNS])
            except sqlite3.IntegrityError:
                raise ValueError(f"a worktree named {row['id']!r} is on record already") from None
            made = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (row["id"],)).fetchone())
            assert made is not None
            return made

        return await self.run(work)

    async def get_tree(self, tree_id: str | None) -> Tree | None:
        if not tree_id:
            return None
        return await self.run(lambda conn: _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone()))

    async def trees(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        session_id: str | None = None,
        commission_id: str | None = None,
        states: Iterable[str] | None = None,
    ) -> list[Tree]:
        """Return the git worktrees on record that fit what is named, the oldest first."""
        wanted = None if states is None else [str(item) for item in states]

        def read(conn: sqlite3.Connection) -> list[Tree]:
            where: list[str] = []
            params: list[Any] = []
            for column, value in (
                ("project", project), ("lanlan_name", lanlan_name), ("session_id", session_id),
                ("commission_id", commission_id),
            ):
                if value is not None:
                    where.append(f"{column} = ?")
                    params.append(value)
            if wanted is not None:
                if not wanted:
                    return []
                where.append(f"state IN ({', '.join('?' for _ in wanted)})")
                params.extend(wanted)
            sql = "SELECT * FROM worktrees" + (f" WHERE {' AND '.join(where)}" if where else "")
            rows = conn.execute(f"{sql} ORDER BY created_at, rowid", params).fetchall()
            return [item for item in (_tree(row) for row in rows) if item is not None]

        return await self.run(read)

    async def update_tree(self, tree_id: str, *, was: Iterable[str] | None = None, **values: Any) -> Tree | None:
        """Write columns of a git worktree's row and return it; None when it is not on record.

        With ``was``, only one that stands in one of those states is
        written (looked at and written in one transaction): None when it
        stands otherwise by now.
        """
        unknown = set(values) - _TREE_UPDATABLE
        if unknown:
            raise ValueError(f"worktree fields that cannot be updated: {sorted(unknown)}")
        if "state" in values and values["state"] not in TREE_STATES:
            raise ValueError(f"unknown state of a worktree {values['state']!r}")
        expected = None if was is None else {str(item) for item in was}

        def work(conn: sqlite3.Connection) -> Tree | None:
            current = _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone())
            if current is None or (expected is not None and current.state not in expected):
                return None
            changes = dict(values)
            if "conflicts" in changes:
                changes["conflicts"] = json.dumps([str(item) for item in changes["conflicts"]], ensure_ascii=False)
            changes["updated_at"] = self._clock()
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE worktrees SET {assignments} WHERE id = ?", [*changes.values(), tree_id])
            return _tree(conn.execute("SELECT * FROM worktrees WHERE id = ?", (tree_id,)).fetchone())

        return await self.run(work)

    async def record_pr_auto_repair_head(self, tree: Tree, head: str) -> None:
        """Record a consumed head if this task is still tracking the same PR from the same prior head."""
        await self.run(lambda conn: conn.execute(
            "UPDATE worktrees SET pr_last_auto_repair_head = ? "
            "WHERE id = ? AND commission_id = ? AND pr_url = ? AND pr_last_auto_repair_head = ?",
            (head, tree.id, tree.commission_id, tree.pr_url, tree.pr_last_auto_repair_head),
        ))

    async def record_project_pr(self, tree: Tree, pr_url: str, *, interrupted_start: bool = False) -> None:
        """Track a delivered project PR and park its interrupted task in the same transaction."""
        only_from = frozenset({"failed", "queued", "working"} if interrupted_start else {"failed", "queued"})

        def work(conn: sqlite3.Connection) -> Transition | None:
            saved = conn.execute(
                "UPDATE worktrees SET state = ?, reason = '', pr_url = ?, updated_at = ?, "
                "pr_auto_repair = CASE WHEN pr_url = ? THEN pr_auto_repair ELSE 0 END, "
                "pr_last_auto_repair_head = CASE WHEN pr_url = ? THEN pr_last_auto_repair_head ELSE '' END "
                "WHERE id = ? AND state = ? AND updated_at = ? AND pr_repository <> ''",
                (
                    TREE_WAITING_FOR_PR, pr_url, self._clock(), pr_url, pr_url,
                    tree.id, tree.state, tree.updated_at,
                ),
            )
            if not saved.rowcount or tree.commission_id is None:
                return None
            current = conn.execute("SELECT workdir FROM commissions WHERE id = ?", (tree.commission_id,)).fetchone()
            if current is None or not same_directory(current["workdir"], tree.workdir):
                return None
            return self._transition(
                conn, tree.commission_id, "blocked", "its project pull request is under review",
                {}, only_from=only_from, waiting_for_project_pr=True,
            )

        result = await self.run(work)
        if result is not None and result.applied:
            self._notify(result.commission, result.previous)

    async def drop_tree(self, tree_id: str) -> bool:
        """Take a git worktree off the record; returns whether it was there."""
        return await self.run(
            lambda conn: conn.execute("DELETE FROM worktrees WHERE id = ?", (tree_id,)).rowcount > 0
        )

    async def change_preset(
        self, session_id: str, preset: str, *, by: str, was: str | None = None, seat: str | None = None,
        without_trees: bool = False, model: dict[str, Any] | None = None, model_set: str | None = None,
    ) -> tuple[Session | None, str, str | None]:
        """Change the preset of a session and put the change on record.

        Returns the session, the preset it had, and the commission the
        change is on record with.

        For a member of a project and a session of one commission
        (``PRESET_CHANGED_KINDS``): raises ``ValueError("not_changeable")``
        for any other, ``ValueError("ended")`` for a session its task
        agent works in no longer or was dismissed from (with nothing
        under way in it), and ``ValueError("changed_meanwhile")`` when
        ``was`` is given and is not the preset it has by now (whoever
        asks looked at the session a while before, and what it found
        allowed is of that preset), or ``model_set`` is given and is
        not what the user set its model to by now (``model`` was chosen
        by that). ``seat`` is written with it when
        given. ``by`` says who changes it (``PRESET_CHANGERS``). With
        ``without_trees``, raises ``ValueError("tree_not_landed")`` while
        a git worktree of the session holds work that is not landed
        (``TREE_STATES_PENDING``, one that is being made included):
        looked for in this transaction, so that none is put on record
        between a look and the write (``add_tree`` with ``seat``).

        What its task agent last knew itself as
        (``Session.preset_told``) is a start's to write, and is left as
        it is here: a start that is under way, which read the preset
        before this, writes what it opened the session as, and the start
        after it sees that this is another. Only where a session was
        started before and nothing is on record (a build before this
        one kept none) is the preset it had put down, so that its task
        agent is told of the change like any other.

        The change is an event of a commission of the session, as every
        event is one of a commission: the one its task agent is at, else
        one that waits for its turn there, else the last one filed in
        it. A session no commission was ever worked on in has none, and
        nothing is recorded but the preset: the third value is None then. Looked at and written in one transaction;
        (None, "", None) for a session that is not on record, and the
        session as it stands with nothing written when it has the
        preset already.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown changer of a preset {by!r}")
        if not isinstance(preset, str) or not preset or preset != preset.strip() or len(preset) > _PRESET_NAME_MAX:
            raise ValueError(f"a preset is named by a short word, not {preset!r}")
        if seat is not None and seat not in SEATS:
            raise ValueError(f"unknown seat of a session {seat!r}")
        # Which model it is sent to as that preset (the columns ``keep_model`` writes), written
        # with the preset: whoever reads the row reads the preset and the model of one and the
        # same, and never the one it was given with the model of the one it had.
        sent_to = dict(model or {})
        unknown = set(sent_to) - {*_MODEL_TEXT_COLUMNS, "model_free"}
        if unknown:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, str, str | None]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, "", None
            if current.kind not in PRESET_CHANGED_KINDS:
                raise ValueError("not_changeable")
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is not None and (
                agent.session_id != current.id
                or (agent.dismissed_at is not None and not self._under_way_in(conn, current.id))
            ):
                # Its task agent works in another session by now, or was dismissed: looked at
                # here, with the write, whatever whoever asks read a while before.
                raise ValueError("ended")
            if was is not None and current.preset != was:
                raise ValueError("changed_meanwhile")
            if current.preset == preset:
                return current, current.preset, None
            if model_set is not None and current.model_set != model_set:
                # The model it is sent to was chosen by whether the user set one for it, as
                # whoever asks read that a while before: set or taken away since, what was
                # chosen is the model of neither.
                raise ValueError("changed_meanwhile")
            if without_trees:
                marks = ", ".join("?" for _ in TREE_STATES_PENDING)
                if conn.execute(
                    f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                    (session_id, *sorted(TREE_STATES_PENDING)),
                ).fetchone():
                    raise ValueError("tree_not_landed")
            changes: dict[str, Any] = {"preset": preset, **sent_to}
            if seat is not None:
                changes["seat"] = seat
            if not current.preset_told and current.session_dir:
                # Started before, with nothing on record of what as (by a build that kept none,
                # or by a start that is under way and has not said yet): as the preset it had.
                # A start that is under way says what it opened it as, over this.
                changes["preset_told"] = current.preset
            if (
                current.session_dir
                and current.model_ident
                and not current.model_was
                and sent_to.get("model_ident") not in (None, current.model_ident)
            ):
                # Its task agent ran where its row says, and the row says another from here on:
                # where it ran is kept until a start sends it there (``model_ran``). (What is
                # kept already is where it ran: nothing has started it since.)
                changes["model_was"] = current.model_ident
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            # The one its task agent is at (at work, or waiting for the user) before one that
            # waits for its turn, and either before one that is over; the last filed of those.
            # (One that rests is not what its task agent is at: it holds no session meanwhile.)
            on = conn.execute(
                "SELECT id FROM commissions WHERE session_id = ? ORDER BY "
                "CASE WHEN status = 'waiting_user' OR (status = 'working' AND resting_since IS NULL) THEN 0 "
                f"WHEN status IN ({_ENDED_MARKS}) THEN 2 ELSE 1 END, created_at DESC, rowid DESC LIMIT 1",
                (session_id, *sorted(ENDED_STATUSES)),
            ).fetchone()
            if on is not None:
                self._event(
                    conn, on["id"], "duty_changed", {"session": session_id, "from": current.preset, "to": preset, "by": by}
                )
            # With its task agent as well, which has it on record whether or not a commission
            # was ever worked on in the session.
            self._agent_event(
                conn, current.agent_id, session_id, "duty_changed", {"from": current.preset, "to": preset, "by": by}
            )
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, current.preset, on["id"] if on is not None else None

        return await self.run(work)

    async def keep_model(self, session_id: str, preset: str, *, model_set: str = "", **columns: Any) -> bool:
        """Write which model a session is sent to, as it was chosen for ``preset``; returns whether it was written.

        ``columns`` are those that say so (``role_models.Choice.columns``).
        Only while the session has that preset: whoever chose a model
        read the preset a while before, and one chosen for a preset the
        session has no longer is not written over what was settled for
        the one it has (``change_preset``, and the model settled anew
        with it). And only while the user has set it to what it was
        chosen by (``model_set``: the slot the user set it to as it was
        read, "" for none): one chosen before the user set another, or
        took the setting away, is not written over that
        (``set_model``). Looked at and written in one statement.
        """
        allowed = {*_MODEL_TEXT_COLUMNS, "model_free"}
        unknown = set(columns) - allowed
        if unknown or not columns:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown) or 'none given'}")
        assignments = ", ".join(f"{name} = ?" for name in columns)

        def work(conn: sqlite3.Connection) -> bool:
            done = conn.execute(
                f"UPDATE sessions SET {assignments} WHERE id = ? AND preset = ? AND model_set = ?",
                [*columns.values(), session_id, preset, model_set],
            )
            return done.rowcount > 0

        return await self.run(work)

    async def set_model(
        self, session_id: str, slot: str, *, was: str | None = None, by: str = "user", preset: str | None = None, **columns: Any
    ) -> tuple[Session | None, str]:
        """Set which model one task agent is sent to, or take that away; returns its session and what was set before.

        ``slot`` is the slot of the model panel the user set it to, ""
        for none: it goes by its preset again. ``columns`` are what its
        row says it is sent to from here on (``role_models.Choice.columns``):
        the slot's model, or its preset's where the setting is taken
        away; none given leaves the row's as they are (no model could
        be told just now). A run under way goes on with the model it
        was opened with; where its task agent last ran is kept until a
        start sends it to the new one (``model_was``, as in
        ``change_preset``).

        For a task agent that lasts (``AGENT_KINDS``), by the session
        it works in: raises ``ValueError("not_settable")`` for any
        other kind, ``ValueError("ended")`` for a session its task
        agent works in no longer or was dismissed from (with nothing
        under way in it), and ``ValueError("changed_meanwhile")`` when
        ``was`` is given and is not what is set by now, or ``preset``
        is given and is not the preset it has by now (the columns of
        one whose setting is taken away were chosen by that). Looked at
        and written in one transaction; on record with the task agent
        (``agent_events``). ``(None, "")`` for a session that is not
        on record; one set to ``slot`` already is returned as it stands.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown setter of a task agent's model {by!r}")
        if not isinstance(slot, str) or slot != slot.strip():
            raise ValueError(f"a model slot is named by its id, not {slot!r}")
        unknown = set(columns) - {*_MODEL_TEXT_COLUMNS, "model_free"}
        if unknown:
            raise ValueError(f"not the columns of a session's model: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, str]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, ""
            if current.kind not in AGENT_KINDS:
                raise ValueError("not_settable")
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is None:
                raise ValueError("not_settable")
            if agent.session_id != current.id or (
                agent.dismissed_at is not None and not self._under_way_in(conn, current.id)
            ):
                raise ValueError("ended")
            if was is not None and current.model_set != was:
                raise ValueError("changed_meanwhile")
            if current.model_set == slot:
                sent_to = columns.get("model_ident")
                again: dict[str, Any] = {
                    name: value for name, value in columns.items() if getattr(current, name) != value
                }
                if slot and sent_to and again:
                    # Set to the same slot again, and on record otherwise than it resolves to by
                    # now: the slot could not be used for good at some start (it was gone, say)
                    # and can be again. All of what it resolves to is written (the model may be
                    # the same and the slot, its key or why it fell back another); nothing new
                    # is on record of what the user set.
                    if (
                        sent_to != current.model_ident
                        and current.session_dir and current.model_ident and not current.model_was
                    ):
                        again["model_was"] = current.model_ident
                    assignments = ", ".join(f"{name} = ?" for name in again)
                    conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*again.values(), session_id])
                    current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
                return current, slot
            if preset is not None and current.preset != preset:
                # What it is sent to without a setting of its own was chosen by the preset
                # whoever asks read: it has another by now, whose model that is not.
                raise ValueError("changed_meanwhile")
            changes: dict[str, Any] = {"model_set": slot, **columns}
            if (
                current.session_dir
                and current.model_ident
                and not current.model_was
                and columns.get("model_ident") not in (None, current.model_ident)
            ):
                changes["model_was"] = current.model_ident
            assignments = ", ".join(f"{name} = ?" for name in changes)
            conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            self._agent_event(
                conn, agent.id, session_id, "model_set", {"from": current.model_set, "to": slot, "by": by}
            )
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, current.model_set

        return await self.run(work)

    async def model_ran(self, session_id: str, ident: str) -> None:
        """Note that a session's task agent was started on a model just now (``Session.model_was``).

        Where that is the model its row says, nothing is left to keep.
        Where the row says another by now (its preset was changed while
        the start was under way), this is where it last ran.
        """

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sessions SET model_was = CASE WHEN model_ident = ? THEN '' ELSE ? END WHERE id = ?",
                (ident, ident, session_id),
            )

        await self.run(work)

    async def preset_was_told(self, session_id: str, preset: str) -> None:
        """Note the preset a session's task agent was started under just now (``Session.preset_told``).

        What the start opened it as, which need not be the preset it has
        by now: one changed while that start was under way is another,
        and the next start is told of the change by the two differing.
        """

        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sessions SET preset_told = ? WHERE id = ? AND preset_told != ?", (preset, session_id, preset)
            )

        await self.run(work)

    async def write_card(self, session_id: str, *, by: str, **lines: Any) -> tuple[Session | None, tuple[str, ...]]:
        """Write lines of a session's card; returns the session and which lines were written.

        ``lines`` are ``title``, ``duty`` and ``summary`` (``CARD_FIELDS``);
        ``by`` says who writes (``CARD_AUTHORS``). A line is written over
        only by one who stands no lower than whoever wrote it: what the
        user wrote only by the user, what the session wrote of itself
        (``"self"``, its ``duty`` and no other line) by itself and the
        user, and what a review or whoever made the session wrote by
        anyone. What is given for a line that is not to be written over
        is dropped, with the other lines still written. A line given as
        None is left alone; an empty one empties the line, and it has no
        author then, unless it is the user who emptied it: that line stays
        the user's, empty. Read and written in one go.

        Raises ``ValueError("ended")`` for a session its task agent
        works in no longer (``recall_agent`` gave it another): its card
        went with it, and what is written here it would not have. Looked
        at with the write, whatever whoever writes read a while before.
        """
        unknown = set(lines) - set(CARD_FIELDS)
        if unknown:
            raise ValueError(f"unknown card lines: {sorted(unknown)}")
        wanted = {name: _card_line(name, value) for name, value in lines.items() if value is not None}
        for name in wanted:
            # Whoever writes is one who may write that line.
            _card_author(name, by)

        def work(conn: sqlite3.Connection) -> tuple[Session | None, tuple[str, ...]]:
            current = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if current is None:
                return None, ()
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (current.agent_id,)).fetchone())
            if agent is not None and agent.session_id != current.id:
                raise ValueError("ended")
            changes: dict[str, Any] = {}
            written: list[str] = []
            for name, value in wanted.items():
                if _CARD_STANDING[by] < _CARD_STANDING.get(getattr(current, f"{name}_by"), 0):
                    continue
                changes[name] = value
                changes[f"{name}_by"] = by if value else _author_of_nothing(by)
                written.append(name)
            if changes:
                assignments = ", ".join(f"{name} = ?" for name in changes)
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*changes.values(), session_id])
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            return kept, tuple(written)

        return await self.run(work)

    async def changes(self) -> int:
        """Return how many rows this ledger has written since it was opened.

        Goes up with every write and with nothing else: two reads that
        give the same number saw the same ledger. Counted by the
        connection itself; asking costs no query. Together with
        ``instance`` it says so across a restart as well.
        """
        return await self.run(lambda conn: conn.total_changes)

    async def board_rows(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        recent_since: float,
        child_since: float,
        day_start: float,
        loose_max: int,
        children_max: int,
        events_each: int,
    ) -> BoardRows:
        """Return the sessions that are on the board, each with the commission in hand and its latest tool calls.

        Not every session there ever was: the leader of every project (of
        ``project`` alone, when one is named; not one the user
        dismissed, unless something is under way in it), and those of its members in
        which a commission is under way, which were in use since
        ``recent_since``, or which was the last in use there for its
        character (a project is shown with who works in it, however long
        ago that was; the members it had before are not); the sessions of one
        commission in which one is under way or which were in use since
        ``recent_since``, ``loose_max`` of them at most and none when a
        project is named; under each of these the task agents it started
        whose starting commission is under way or changed since
        ``child_since`` (``children_max`` at most, the ones last in use),
        and its copies that are open or have a commission under way.
        ``lanlan_name`` leaves one character's.

        The commission in hand is the one under way in the session: the
        one at work or waiting for the user before one that rests, and
        that before one that waits for its turn. Of its events the latest
        ``events_each`` are read, and the tool calls among them handed
        back; no more of the events table is looked at. ``done_today``
        counts her own commissions that were done since ``day_start``,
        by project. One transaction: what is handed back fits together.
        """
        under_way = sorted(UNDER_WAY_STATUSES)
        marks = ", ".join("?" for _ in under_way)
        live = sorted(LIVE_SESSION_STATUSES)
        who = " AND lanlan_name = ?" if lanlan_name is not None else ""
        who_s = " AND s.lanlan_name = ?" if lanlan_name is not None else ""
        # Whether a session is one its task agent works in and was not dismissed from (``a``
        # is its row of ``agents``): one that is not is on the board only while something is
        # under way in it.
        in_post = "({0}.id IS NULL OR ({0}.session_id = {1}.id AND {0}.dismissed_at IS NULL))"
        # When a session was last in use: when a commission of it last changed, or when its task
        # agent was last recalled if that was later.
        used = "MAX({1}.last_active_at, COALESCE({0}.recalled_at, 0))"
        whose = [lanlan_name] if lanlan_name is not None else []

        def chunks(items: list[str], size: int = 400) -> Iterable[list[str]]:
            for start in range(0, len(items), size):
                yield items[start : start + size]

        def rank(item: Commission) -> int:
            if item.status == "queued":
                return 2
            return 1 if item.resting else 0

        def work(conn: sqlite3.Connection) -> BoardRows:
            def sessions_of(sql: str, params: list[Any]) -> list[Session]:
                return [item for item in (_session(row) for row in conn.execute(sql, params).fetchall()) if item]

            of_project = " AND project = ?" if project is not None else ""
            named = [project] if project is not None else []
            # A leader before the members of its project.
            of_project_s = " AND s.project = ?" if project is not None else ""
            # (One the user dismissed, like a member: only while something is under way in it.)
            leads = sessions_of(
                "SELECT s.* FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id "
                f"WHERE s.kind = 'project'{who_s}{of_project_s} AND ({in_post.format('a', 's')} OR EXISTS ("
                f"SELECT 1 FROM commissions WHERE commissions.session_id = s.id AND commissions.status IN ({marks}))) "
                "ORDER BY s.last_active_at DESC, s.rowid DESC",
                [*whose, *named, *under_way],
            )
            leads += sessions_of(
                "SELECT * FROM (SELECT s.*, s.rowid AS number, EXISTS (SELECT 1 FROM commissions "
                f"WHERE commissions.session_id = s.id AND commissions.status IN ({marks})) AS under_way, "
                f"{in_post.format('a', 's')} AS in_post, {used.format('a', 's')} AS used_at, "
                "NOT EXISTS (SELECT 1 FROM sessions o LEFT JOIN agents b ON b.id = o.agent_id "
                "WHERE o.kind = 'line' AND o.lanlan_name = s.lanlan_name "
                f"AND o.project = s.project AND {in_post.format('b', 'o')} AND ({used.format('b', 'o')} > {used.format('a', 's')} "
                f"OR ({used.format('b', 'o')} = {used.format('a', 's')} AND o.rowid > s.rowid))) AS latest "
                f"FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id WHERE s.kind = 'line'{who_s}{of_project_s}) "
                "WHERE under_way OR (in_post AND (latest OR used_at >= ?)) "
                "ORDER BY under_way DESC, used_at DESC, number DESC",
                [*under_way, *whose, *named, recent_since],
            )
            if project is None:
                leads += sessions_of(
                    "SELECT * FROM (SELECT s.*, s.rowid AS number, EXISTS (SELECT 1 FROM commissions "
                    f"WHERE commissions.session_id = s.id AND commissions.status IN ({marks})) AS under_way, "
                    f"{in_post.format('a', 's')} AS in_post, {used.format('a', 's')} AS used_at "
                    f"FROM sessions s LEFT JOIN agents a ON a.id = s.agent_id WHERE s.kind = 'single'{who_s}) "
                    "WHERE under_way OR (in_post AND used_at >= ?) "
                    "ORDER BY under_way DESC, used_at DESC, number DESC LIMIT ?",
                    [*under_way, *whose, recent_since, int(loose_max)],
                )
            helpers: list[Session] = []
            shown: dict[str, int] = {}
            for some in chunks([item.id for item in leads]):
                holes = ", ".join("?" for _ in some)
                started = sessions_of(
                    "SELECT s.* FROM sessions s JOIN commissions c ON c.id = s.id JOIN commissions p ON p.id = c.parent_id "
                    f"WHERE s.kind = 'child' AND s.parent_id IN ({holes}) AND (p.status IN ({marks}) OR p.updated_at >= ?) "
                    "ORDER BY s.last_active_at DESC, s.rowid DESC",
                    [*some, *under_way, child_since],
                )
                for item in started:
                    count = shown.get(item.parent_id or "", 0)
                    if count < children_max:
                        shown[item.parent_id or ""] = count + 1
                        helpers.append(item)
                helpers += sessions_of(
                    f"SELECT s.* FROM sessions s WHERE s.kind = 'fork' AND s.forked_from IN ({holes}) AND ("
                    f"s.status IN ({', '.join('?' for _ in live)}) OR EXISTS (SELECT 1 FROM commissions c "
                    f"WHERE c.session_id = s.id AND c.status IN ({marks}))) ORDER BY s.last_active_at DESC, s.rowid DESC",
                    [*some, *live, *under_way],
                )
            found = [*leads, *helpers]
            in_hand: dict[str, Commission] = {}
            tool_calls: dict[str, tuple[dict[str, Any], ...]] = {}
            for session in found:
                rows = conn.execute(
                    f"SELECT * FROM commissions WHERE session_id = ? AND status IN ({marks}) ORDER BY created_at, rowid",
                    [session.id, *under_way],
                ).fetchall()
                under = [item for item in (_commission(row) for row in rows) if item]
                if not under:
                    continue
                commission = min(under, key=rank)
                in_hand[session.id] = commission
                tool_calls[commission.id] = self._read_latest_tool_calls_conn(conn, commission.id, int(events_each))
            done = conn.execute(
                "SELECT project, COUNT(*) AS done FROM commissions WHERE status = 'done' AND parent_id IS NULL "
                f"AND project IS NOT NULL AND ended_at >= ?{who} GROUP BY project",
                [day_start, *whose],
            ).fetchall()
            channel_bindings: list[ChannelBinding] = []
            channel_sessions: list[Session] = []
            if project is None:
                channel_bindings = self._list_channel_bindings_work(conn, lanlan_name=lanlan_name)
                if channel_bindings:
                    bound_ids = sorted({item.session_id for item in channel_bindings if item.session_id})
                    for some in chunks(bound_ids):
                        holes = ", ".join("?" for _ in some)
                        channel_sessions.extend(
                            sessions_of(
                                f"SELECT * FROM sessions WHERE id IN ({holes}) AND kind = ?",
                                [*some, SESSION_KIND_DIALOGUE],
                            )
                        )
            agents: dict[str, Agent] = {}
            all_agent_ids = sorted(
                {item.agent_id for item in (*found, *channel_sessions) if item.agent_id}
            )
            for some in chunks(all_agent_ids):
                holes = ", ".join("?" for _ in some)
                for row in conn.execute(f"SELECT * FROM agents WHERE id IN ({holes})", some).fetchall():
                    agent = _agent(row)
                    if agent is not None:
                        agents[agent.id] = agent
            return BoardRows(
                sessions=tuple(found),
                in_hand=in_hand,
                tool_calls=tool_calls,
                done_today={row["project"]: int(row["done"]) for row in done},
                changes=conn.total_changes,
                agents=agents,
                done={agent_id: growth.read_done(conn, agent_id) for agent_id in agents},
                channel_bindings=tuple(channel_bindings),
                channel_sessions=tuple(channel_sessions),
            )

        return await self.run(work)

    async def settle_session(self, session_id: str, commission_id: str) -> Commission | None:
        """Write where a session stands once the commission that holds it has left its runtime.

        ``waiting`` when that commission waits for the user, ``closed``
        when it is over. Read and written together: a commission that was
        taken up again meanwhile (the user answered, say) is queued or at
        work, which was written of the session with its own status, and
        that stands; a look that began before it is not to write over it.

        A session whose conversation was removed, being old, and that no
        runtime had open since stays ``cleared``: a commission that gets
        to work in it writes that it is at work, so one that is still
        ``cleared`` was held by a commission that failed, or was stopped,
        before that. Nothing is in it.

        A commission that rests has left the runtime for as long as it
        rests: its session is ``closed`` like that of one that is over,
        and is opened again when it is woken.

        Returns the commission as it was read here, in the same
        transaction as the write: whoever lets the hold go decides by what
        the status was written from, not by a later read. A commission
        that ended just after this read had its session left as it was;
        the look its end brings writes it then.
        """

        def work(conn: sqlite3.Connection) -> Commission | None:
            row = conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            commission = _commission(row)
            if commission is not None and commission.session_id != session_id:
                conn.execute("UPDATE sessions SET status = 'closed' WHERE id = ? AND status != 'cleared'", (session_id,))
                return commission
            status = commission.status if commission is not None else None
            resting = status == "working" and commission.resting_since is not None
            if status in ("queued", "working") and not resting:
                return commission
            if status == "waiting_user":
                conn.execute("UPDATE sessions SET status = 'waiting' WHERE id = ?", (session_id,))
            else:
                conn.execute("UPDATE sessions SET status = 'closed' WHERE id = ? AND status != 'cleared'", (session_id,))
            return commission

        return await self.run(work)

    async def mark_session_cleared(self, session_id: str) -> None:
        """Put on record that what was said in a session is gone, being old.

        With the session, which is ``cleared``, and with each commission
        of it, which gets a ``session_cleaned`` event that names the
        session: written together, or not at all.
        """

        def work(conn: sqlite3.Connection) -> None:
            srow = conn.execute("SELECT space_tainted FROM sessions WHERE id = ?", (session_id,)).fetchone()
            was_tainted = bool(srow is not None and srow["space_tainted"])
            conn.execute("UPDATE sessions SET status = 'cleared', space_tainted = 0 WHERE id = ?", (session_id,))
            rows = conn.execute(
                "SELECT id FROM commissions WHERE session_id = ? ORDER BY created_at, rowid", (session_id,)
            ).fetchall()
            payload: dict[str, Any] = {"session_id": session_id}
            if was_tainted:
                payload["space_tainted"] = 1
            for row in rows:
                self._event(conn, row["id"], "session_cleaned", payload)

        await self.run(work)

    async def find_sessions(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        kinds: Iterable[str] | None = None,
        status: str | None = None,
        limit: int = 200,
        commissions_each: int = 3,
    ) -> list[SessionRow]:
        """Return sessions, the one last in use first, each with the commissions last worked on in it.

        Of every character unless ``lanlan_name`` names one; ``project``,
        ``kind`` (or ``kinds``, any of several) and ``status`` narrow it
        down the same way. ``limit`` is how many sessions are looked at,
        the ones last in use among those that are asked for: what a
        caller looks through for words (``TaskAgentManager``) is that many
        rows and no more, however many sessions there are, and the kinds
        it does not want take up none of them.
        """
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (("lanlan_name", lanlan_name), ("project", project), ("kind", kind), ("status", status)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if kinds is not None:
            wanted = [str(item) for item in kinds]
            clauses.append(f"kind IN ({', '.join('?' for _ in wanted)})" if wanted else "0")
            params.extend(wanted)
        sql = "SELECT * FROM sessions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY last_active_at DESC, rowid DESC LIMIT ?"
        params.append(int(limit))

        def work(conn: sqlite3.Connection) -> list[SessionRow]:
            found = [item for item in (_session(row) for row in conn.execute(sql, params).fetchall()) if item]
            rows: list[SessionRow] = []
            for session in found:
                last = conn.execute(
                    "SELECT * FROM commissions WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (session.id, int(commissions_each)),
                ).fetchall()
                rows.append(SessionRow(session, tuple(item for item in (_commission(row) for row in last) if item)))
            return rows

        return await self.run(work)

    async def sessions_named(self, name: str) -> list[Session]:
        """Return the sessions addressed by ``name``: the one whose id it is, or those called so or whose id begins with it.

        An id addresses one session and nothing else, whatever any session
        is called. Short of that, a name belongs to one session of a
        character, two characters may each have a session of the same
        name, and what a session is called may be how another's id
        begins (eight characters of an id or more are taken for its
        beginning): every one of these comes back, and with more than one
        the caller says so and has the whole id named.
        """
        wanted = " ".join(str(name or "").split())
        if not wanted:
            return []

        def work(conn: sqlite3.Connection) -> list[Session]:
            exact = conn.execute("SELECT * FROM sessions WHERE id = ?", (wanted,)).fetchall()
            if exact:
                return [item for item in (_session(row) for row in exact) if item]
            rows = conn.execute(
                "SELECT * FROM sessions WHERE name = ? ORDER BY last_active_at DESC, rowid DESC", (wanted,)
            ).fetchall()
            if len(wanted) >= 8 and all(char in "0123456789abcdefABCDEF" for char in wanted):
                seen = {row["id"] for row in rows}
                begun = conn.execute(
                    "SELECT * FROM sessions WHERE id LIKE ? ORDER BY last_active_at DESC, rowid DESC",
                    (wanted.lower() + "%",),
                ).fetchall()
                rows = [*rows, *(row for row in begun if row["id"] not in seen)]
            return [item for item in (_session(row) for row in rows) if item]

        return await self.run(work)

    async def session_places(self) -> list[tuple[str, str | None, str | None]]:
        """Return ``(id, workdir, session_dir)`` of every session that has either on record."""

        def work(conn: sqlite3.Connection) -> list[tuple[str, str | None, str | None]]:
            rows = conn.execute(
                "SELECT id, workdir, session_dir FROM sessions WHERE workdir IS NOT NULL OR session_dir IS NOT NULL"
            ).fetchall()
            return [(row["id"], row["workdir"], row["session_dir"]) for row in rows]

        return await self.run(work)

    async def last_commission(self, session_id: str) -> Commission | None:
        """Return the commission that was last given to a session, or None."""
        found = await self.select(session_id=session_id, limit=1)
        return found[0] if found else None

    async def session_alive(self, session: Session | None, now: float | None = None) -> bool:
        """Whether a session can still be gone on with: given notes, asked, woken, taken up again, summed up.

        The one place that says so; everything that would give a session
        new work asks here. Only a session of one commission (kind
        ``single``) and a member of a project (kind ``line``) stop taking
        work. One in which a commission is under way
        (``UNDER_WAY_STATUSES``: at work, queued, waiting for the user, or
        resting until what it asked to be woken for comes) always takes
        work: what is under way is seen through. With none under way it
        takes none once its task agent is shelved (``Agent.shelved``):
        the user dismissed it, it works in another session by now, or
        its last commission ended ``SESSION_SINGLE_LIFETIME_DAYS`` days
        ago (that day counts as over) and the user did not recall it
        since. The age is that of ``Session.last_active_at``: written
        whenever a commission in the session changes its status, so, with
        none under way, it is when the last one ended. What other
        sessions write to it, what a request of it used, and the host
        summing it up do not move it. A shelved task agent takes work
        again once the user recalls it (``recall_agent``). The leader of
        a project is not shelved for being out of use (an old one is
        cleaned up, and the next commission starts over in it), and
        takes none once the user dismissed it; the sessions of task agents
        another one started, and copies, have their own rules and are
        reported alive here. No session is not alive.

        ``now`` is the moment asked about (the ledger's clock by default).
        Asked of the ledger every time, with what is under way in the
        session, in one go: whoever read the session may have read it a
        moment ago, and it may have been dismissed since.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if session is None:
            return False
        if session.kind not in AGENT_KINDS:
            return True
        at = self._clock() if now is None else now
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> bool:
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            if kept is None:
                return False
            if self._under_way_in(conn, kept.id):
                return True
            return not self._shelved(conn, kept, at, lifetime)

        return await self.run(work)

    async def goes_on_in(self, session_id: str | None, *, out_of_copy: bool = True) -> bool:
        """Whether what was worked on in a session is gone on with there: taken up again, or followed up.

        More than that the session is alive (``session_alive``), in two
        ways. What follows a commission that was carried on in a copy
        the host made for it is the session's the copy was made of
        (``TaskAgentManager._out_of_copy``, ``_back_from_copy``), so it
        is that session that is asked: a copy is no task agent's own,
        and is alive whatever became of the task agent it is a copy of.
        ``out_of_copy`` says that the commission is of the kind that is
        moved so (hers, and not one a task agent started or was asked).
        And a session whose task agent was dismissed, or works in
        another by now, is gone on with in nothing, also while a
        commission filed in it a moment before that is seen through
        there and keeps it alive. False for no session.
        """
        place = await self.get_session(session_id) if session_id else None
        if (
            out_of_copy
            and place is not None
            and place.kind == "fork"
            and place.forked_from
            and await self.carried_on_in(place.id)
        ):
            place = await self.get_session(place.forked_from)
        if place is None or not await self.session_alive(place):
            return False
        agent = await self.agent_of(place.id)
        return agent is None or (agent.session_id == place.id and agent.dismissed_at is None)

    # -- task agents that last ---------------------------------------------

    @staticmethod
    def _under_way_in(conn: sqlite3.Connection, session_id: str, *, copies: bool = False) -> bool:
        """Whether a commission is under way in a session (``UNDER_WAY_STATUSES``).

        With ``copies``, in it or in a copy made of it (or of one of
        those): one of its commissions may be carried on there, and a
        copy is on the board under the session it was made of only.
        """
        marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)
        where = "session_id = ?"
        if copies:
            where = (
                "session_id IN (WITH RECURSIVE mine(id) AS (SELECT ? UNION SELECT f.id FROM sessions f "
                "JOIN mine ON f.forked_from = mine.id WHERE f.kind = 'fork') SELECT id FROM mine)"
            )
        return (
            conn.execute(
                f"SELECT 1 FROM commissions WHERE {where} AND status IN ({marks}) LIMIT 1",
                (session_id, *sorted(UNDER_WAY_STATUSES)),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _shelved(conn: sqlite3.Connection, session: Session, now: float, lifetime: float) -> str:
        """Return how a session with nothing under way in it stands (``SHELVED``), by its task agent.

        One with no task agent on record (none of a kind that has one
        is without, in a ledger of this build) goes by its own age.
        """
        if session.kind not in AGENT_KINDS:
            return ""
        agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
        if agent is None:
            effective = lifetime if math.isinf(lifetime) else session_idle_lifetime(session, lifetime)
            return "idle" if session.kind in SHELVED_KINDS and now - session.last_active_at >= effective else ""
        return agent.shelved(session, now, lifetime)

    async def discard_unbriefed_session(self, session_id: str) -> bool:
        """Atomically remove an ad-hoc member shell that never received any work or references.

        Only removes a ``kind='line'`` session with ``adhoc != 0`` when it has
        zero commissions, child/fork sessions, messages, wake requests,
        worktrees, cron jobs, or channel bindings attached, and deletes its
        dedicated ``agents`` / ``agent_events`` rows alongside it so a failed
        briefing frees the project slot immediately. Returns whether removed.
        """

        def work(conn: sqlite3.Connection) -> bool:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None or session.kind != "line" or not session.adhoc:
                return False
            checks: tuple[tuple[str, tuple[Any, ...]], ...] = (
                ("SELECT 1 FROM commissions WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM sessions WHERE parent_id = ? OR forked_from = ? LIMIT 1", (session.id, session.id)),
                ("SELECT 1 FROM messages WHERE from_session = ? OR to_session = ? LIMIT 1", (session.id, session.id)),
                ("SELECT 1 FROM wake_requests WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM worktrees WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM cron_jobs WHERE session_id = ? LIMIT 1", (session.id,)),
                ("SELECT 1 FROM channel_bindings WHERE session_id = ? LIMIT 1", (session.id,)),
            )
            for sql, params in checks:
                if conn.execute(sql, params).fetchone() is not None:
                    return False
            if session.agent_id:
                other = conn.execute(
                    "SELECT 1 FROM sessions WHERE agent_id = ? AND id != ? LIMIT 1",
                    (session.agent_id, session.id),
                ).fetchone()
                if other is not None:
                    return False
                conn.execute(
                    "DELETE FROM agent_events WHERE agent_id = ? OR session_id = ?",
                    (session.agent_id, session.id),
                )
                conn.execute("DELETE FROM agents WHERE id = ?", (session.agent_id,))
            else:
                conn.execute("DELETE FROM agent_events WHERE session_id = ?", (session.id,))
            cursor = conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,))
            return cursor.rowcount > 0

        return await self.run(work)

    def _agent_event(
        self, conn: sqlite3.Connection, agent_id: str | None, session_id: str | None, kind: str, payload: dict[str, Any]
    ) -> None:
        """Put something on record of a task agent itself (``AGENT_EVENT_KINDS``); nothing for a session that has none."""
        if not agent_id:
            return
        if kind not in AGENT_EVENT_KINDS:
            raise ValueError(f"unknown event of a task agent {kind!r}")
        conn.execute(
            "INSERT INTO agent_events (agent_id, session_id, ts, type, payload) VALUES (?, ?, ?, ?, ?)",
            (agent_id, session_id, self._clock(), kind, _dump(payload)),
        )

    def _event_of_session(self, conn: sqlite3.Connection, session_id: str, kind: str, payload: dict[str, Any]) -> str | None:
        """Note something with the commission last filed in a session, for whoever reads what happened by commissions.

        Returns that commission's id; None, with nothing noted, for a
        session no commission was ever filed in.
        """
        on = conn.execute(
            "SELECT id FROM commissions WHERE session_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,)
        ).fetchone()
        if on is None:
            return None
        self._event(conn, on["id"], kind, payload)
        return str(on["id"])

    async def known_session_dir_refs(self) -> tuple[set[str], set[str]]:
        """Return ``(known_ids, known_dirs)`` referenced by any session or commission row.

        ``known_ids`` contains every ``sessions.id`` and ``commissions.id`` on
        record (legacy commissions may own ``projects/<p>/sessions/<cid>``).
        ``known_dirs`` contains every normalized non-empty ``session_dir``
        recorded on either table. Read inside one transaction for orphan
        directory reconciliation.
        """
        import os

        def work(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
            known_ids: set[str] = set()
            known_dirs: set[str] = set()
            for table in ("sessions", "commissions"):
                for row in conn.execute(f"SELECT id, session_dir FROM {table}"):
                    rid = row["id"]
                    if rid:
                        known_ids.add(str(rid))
                    sdir = row["session_dir"]
                    if sdir:
                        known_dirs.add(os.path.normcase(os.path.normpath(str(sdir))))
            return known_ids, known_dirs

        return await self.run(work)

    async def agent_of(self, session_id: str | None) -> Agent | None:
        """Return the task agent a session is one of; None for a session that has none, or is not on record."""
        if not session_id:
            return None
        return await self.run(
            lambda conn: _agent(
                conn.execute(
                    "SELECT a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id = ?", (session_id,)
                ).fetchone()
            )
        )

    async def familiar_of(self, commission_id: str) -> dict[str, Any] | None:
        """Return who works on a commission, as a page that shows it says so; None where no task agent does.

        ``{"session_id", "preset", "title", "level", "leveled",
        "reached"}``: the session its task agent works in, with the
        preset and the title on its card; the level that one has now
        (``growth.level_of``); whether this commission, being done,
        brought it to a level, and to which (``reached``; None where
        it brought none), which is not the one it has now once another
        commission brought the next.
        Of the task agent the commission's session counts for (that of
        the session a copy was made of). One transaction.
        """

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute("SELECT session_id FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            agent_id = growth.read_agent_of(conn, row["session_id"]) if row is not None else None
            if agent_id is None:
                return None
            who = conn.execute(
                "SELECT s.id, s.preset, s.title FROM agents a JOIN sessions s ON s.id = a.session_id WHERE a.id = ?",
                (agent_id,),
            ).fetchone()
            if who is None:
                return None
            leveled = conn.execute(
                "SELECT json_extract(payload, '$.level') AS level FROM agent_events WHERE agent_id = ? "
                "AND type = 'level_up' AND json_valid(payload) AND json_extract(payload, '$.commission') = ? "
                "ORDER BY id DESC LIMIT 1",
                (agent_id, commission_id),
            ).fetchone()
            reached = leveled["level"] if leveled is not None else None
            return {
                "session_id": str(who["id"]),
                "preset": str(who["preset"] or ""),
                "title": str(who["title"] or ""),
                "level": growth.level_of(growth.read_done(conn, agent_id)),
                "leveled": leveled is not None,
                "reached": int(reached) if isinstance(reached, int) else None,
            }

        return await self.run(work)

    async def agents_of(self, session_ids: Iterable[str]) -> dict[str, Agent]:
        """Return the task agents these sessions are sessions of, by session; those with none left out."""
        wanted = sorted({str(item) for item in session_ids if item})

        def read(conn: sqlite3.Connection) -> dict[str, Agent]:
            found: dict[str, Agent] = {}
            for start in range(0, len(wanted), 400):
                part = wanted[start : start + 400]
                marks = ", ".join("?" for _ in part)
                for row in conn.execute(
                    f"SELECT s.id AS of_session, a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id IN ({marks})",
                    part,
                ).fetchall():
                    agent = _agent(row)
                    if agent is not None:
                        found[str(row["of_session"])] = agent
            return found

        if not wanted:
            return {}
        return await self.run(read)

    async def shelved(self, session: Session | None, now: float | None = None) -> str:
        """Return how a session stands as one that takes work (``SHELVED``); "" for one that does, and for none.

        "" as well while a commission is under way in it, whatever
        became of its task agent: ``session_alive`` says the same.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if session is None or session.kind not in AGENT_KINDS:
            return ""
        at = self._clock() if now is None else now
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> str:
            kept = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            if kept is None or self._under_way_in(conn, kept.id):
                return ""
            return self._shelved(conn, kept, at, lifetime)

        return await self.run(work)

    async def dismiss_agent(self, session_id: str, *, by: str = "user") -> tuple[Session | None, Agent | None, bool]:
        """Dismiss the task agent of a session: it takes no work until it is recalled. Returns it, and whether it was.

        For a project's leader, a member of a project and a task agent
        of one commission (``AGENT_KINDS``), by the session it works in.
        Nothing of it is removed. A project whose leader is dismissed
        has none from here on (``lead_session``): its commissions go to
        its members. Raises ``ValueError`` with a code:
        ``not_dismissable`` (its kind, or a session its task agent works
        in no longer), ``at_work`` while a commission is under way in it
        or in a copy made of its session (``UNDER_WAY_STATUSES``:
        whoever dismisses it stops that first, or waits; one in a copy
        is its work as well, and would be off the board with it),
        ``tree_not_landed`` while a git worktree of it holds
        work that is not landed (``TREE_STATES_PENDING``: what clashes
        when that is landed goes back to it to be merged). One that is
        dismissed already is returned as it stands, with False.
        ``(None, None, False)`` for a session that is not on record.

        Looked at and written in one transaction: no commission is
        filed in it, and no worktree put on record for it, between the
        look and the write. One filed in it after this by whoever read
        that it takes work a moment before is seen through
        (``session_alive``), and it is shelved once that is over.

        On record with the task agent (``agent_events``), and with the
        commission last filed in the session where there is one.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown dismisser of a task agent {by!r}")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_dismissable")
            if agent.dismissed_at is not None:
                return session, agent, False
            if self._under_way_in(conn, session.id, copies=True):
                raise ValueError("at_work")
            marks = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                (session.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            conn.execute("UPDATE agents SET dismissed_at = ? WHERE id = ?", (self._clock(), agent.id))
            self._agent_event(conn, agent.id, session.id, "dismissed", {"by": by, "project": session.project})
            self._event_of_session(conn, session.id, "dismissed", {"session": session.id, "by": by})
            kept = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone())
            return session, kept, True

        return await self.run(work)

    async def rename_agent(
        self, session_id: str, name: str, *, by: str = "user"
    ) -> tuple[Session | None, Agent | None, bool]:
        """Rename a familiar (its ``agents`` row and current ``sessions`` row).

        Raises ``ValueError("bad_name")`` for blank or over-long names,
        ``ValueError("not_renameable")`` for non-familiar sessions or superseded
        sessions, and ``ValueError("name_taken")`` when another session of the
        same character already holds that name.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown renamer of a task agent {by!r}")
        clean = " ".join(str(name or "").split())
        if not clean or len(clean) > 64:
            raise ValueError("bad_name")

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_renameable")
            if session.name == clean and agent.name == clean:
                return session, agent, False
            clash = conn.execute(
                "SELECT id FROM sessions WHERE lanlan_name = ? AND name = ? AND id != ? LIMIT 1",
                (session.lanlan_name, clean, session.id),
            ).fetchone()
            if clash is not None:
                raise ValueError("name_taken")
            old_name = session.name
            try:
                conn.execute("UPDATE sessions SET name = ? WHERE id = ?", (clean, session.id))
            except sqlite3.IntegrityError:
                raise ValueError("name_taken") from None
            conn.execute("UPDATE agents SET name = ? WHERE id = ?", (clean, agent.id))
            self._agent_event(conn, agent.id, session.id, "renamed", {"by": by, "was": old_name, "name": clean})
            self._event_of_session(conn, session.id, "renamed", {"session": session.id, "by": by, "was": old_name, "name": clean})
            updated_session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
            updated_agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone())
            return updated_session, updated_agent, True

        return await self.run(work)

    async def merge_agents(
        self, session_id: str, into_session_id: str, *, by: str = "user", told: bool = False
    ) -> tuple[Session | None, Session | None, tuple[str, ...]]:
        """Merge one member of a project into another: the one that stays takes over all the other was and had.

        Returns the session of the one that stays, the session the
        other worked in, and the commissions that passed from the one
        to the other (their ids, in the order they wait in).
        ``(None, None, ())`` when either session is not on record.

        The other is no task agent of its own from here on (the owner,
        2026-11-29): it is not shelved, and nobody recalls it. Every
        session it worked in, with the commissions that were worked on
        there, and what is on record of it (``agent_events``), are the
        one's that stays; so what that one has done (``resume``) is
        what both did. The commissions queued for the other that were
        never started pass to the one that stays, behind what waits for
        it already. What was said in the other's sessions stays where
        it is, read only (``read_session``): no conversation is joined
        to another. The card of the one that stays says in its summary
        what the other took and did, where no one but a review wrote
        that line, within the line's cap.

        Both are members of the same project of one character, each by
        the session it works in. Raises ``ValueError`` with a code:
        ``not_mergeable`` (a kind that is not a member's, a session its
        task agent works in no longer, another project, or the same
        task agent twice), ``ended`` (the one that is to stay takes no
        work), ``at_work`` (a commission of the other was started and
        is under way, in its session or in a copy of it: that is seen
        through or stopped first), ``tree_not_landed`` (a git worktree
        of the other holds work that is not landed: the user sees to
        that first).

        Looked at and written in one transaction. On record with the
        task agent that stays (``merged``; ``told`` says that it knows,
        being the one that asked for it) and with the commission last
        filed in its session where there is one.
        """
        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown merger of task agents {by!r}")
        from config.nekopower_settings import CARD_SUMMARY_MAX_TOKENS, SESSION_SINGLE_LIFETIME_DAYS
        from utils.tokenize import count_tokens, truncate_to_tokens

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Session | None, tuple[str, ...]]:
            gone = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            stays = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (into_session_id,)).fetchone())
            if gone is None or stays is None:
                return None, None, ()
            theirs = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (gone.agent_id,)).fetchone())
            mine = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (stays.agent_id,)).fetchone())
            if (
                gone.kind != "line"
                or stays.kind != "line"
                or theirs is None
                or mine is None
                or theirs.id == mine.id
                or theirs.session_id != gone.id
                or mine.session_id != stays.id
                or gone.lanlan_name != stays.lanlan_name
                or not gone.project
                or gone.project != stays.project
            ):
                raise ValueError("not_mergeable")
            if not self._under_way_in(conn, stays.id) and self._shelved(conn, stays, self._clock(), lifetime):
                raise ValueError("ended")
            # Under way and begun, in its session or a copy of it: its own to see through.
            marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)
            begun = conn.execute(
                "SELECT 1 FROM commissions WHERE session_id IN (WITH RECURSIVE its(id) AS (SELECT ? UNION "
                "SELECT f.id FROM sessions f JOIN its ON f.forked_from = its.id WHERE f.kind = 'fork') SELECT id FROM its) "
                f"AND status IN ({marks}) AND NOT (status = 'queued' AND started_at IS NULL AND session_id = ?) LIMIT 1",
                (gone.id, *sorted(UNDER_WAY_STATUSES), gone.id),
            ).fetchone()
            if begun is not None:
                raise ValueError("at_work")
            pending = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({pending}) LIMIT 1",
                (gone.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            passed = tuple(
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM commissions WHERE session_id = ? AND status = 'queued' AND started_at IS NULL "
                    "ORDER BY created_at, rowid",
                    (gone.id,),
                ).fetchall()
            )
            for commission_id in passed:
                self._set_session(conn, commission_id, stays.id)
                self._event(conn, commission_id, "merged", {"from": gone.id, "to": stays.id, "name": gone.name, "by": by})
            had = growth.level_of(growth.read_done(conn, mine.id))
            # (The levels it reached were its own: the one that stays is counted anew, below.)
            conn.execute("DELETE FROM agent_events WHERE agent_id = ? AND type = 'level_up'", (theirs.id,))
            # All it worked in, and all that is on record of it, are the other's from here on.
            conn.execute("UPDATE sessions SET agent_id = ? WHERE agent_id = ?", (mine.id, theirs.id))
            conn.execute("UPDATE agent_events SET agent_id = ? WHERE agent_id = ?", (mine.id, theirs.id))
            conn.execute("DELETE FROM agents WHERE id = ?", (theirs.id,))
            if _CARD_STANDING.get(stays.summary_by, 0) <= _CARD_STANDING["review"]:
                took = " ".join(part for part in (gone.duty, gone.summary) if part)
                if took:
                    more = truncate_to_tokens(f"{gone.name}: {took}", CARD_SUMMARY_MAX_TOKENS // 2)
                    kept = truncate_to_tokens(stays.summary, max(CARD_SUMMARY_MAX_TOKENS - count_tokens(more) - 2, 0))
                    summary = _card_line("summary", f"{kept} / {more}" if kept else more)
                    conn.execute(
                        "UPDATE sessions SET summary = ?, summary_by = ? WHERE id = ?",
                        (summary, stays.summary_by or "review", stays.id),
                    )
            noted = {
                "from_agent": theirs.id, "from_session": gone.id, "name": gone.name, "title": gone.title,
                "duty": gone.duty, "summary": gone.summary, "commissions": len(passed), "by": by, "told": bool(told),
            }
            self._agent_event(conn, mine.id, stays.id, "merged", noted)
            # What both did is the one's that stays: it may have reached a level by that.
            together = growth.read_done(conn, mine.id)
            if growth.level_of(together) > had:
                self._agent_event(
                    conn, mine.id, stays.id, "level_up",
                    {"level": growth.level_of(together), "was": had, "done": together, "commission": None},
                )
            if not passed:
                # (With those that passed it is on record already, each with its own.)
                self._event_of_session(
                    conn, stays.id, "merged", {"from": gone.id, "to": stays.id, "name": gone.name, "by": by}
                )
            now = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (stays.id,)).fetchone())
            was = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (gone.id,)).fetchone())
            return now, was, passed

        return await self.run(work)

    async def merged_since(self, session_id: str) -> list[dict[str, Any]]:
        """Return the task agents that were merged into a session's and that it was not told of yet, the earliest first.

        Each is on record with it (``merged``); one it asked for
        itself, or was told of since (``merged_told``), is left out
        (``told``). Each with the row it is on record as
        (``event_id``), by which it is noted as told. Empty for a
        session that is no task agent's own.
        """

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            row = conn.execute("SELECT agent_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None or not row["agent_id"]:
                return []
            found = []
            for event in conn.execute(
                "SELECT id, payload FROM agent_events WHERE agent_id = ? AND session_id = ? AND type = 'merged' ORDER BY id",
                (row["agent_id"], session_id),
            ).fetchall():
                said = _load(event["payload"])
                if not said.get("told"):
                    found.append({**said, "event_id": int(event["id"])})
            return found

        return await self.run(work)

    async def merged_told(self, event_ids: Iterable[int]) -> None:
        """Note that a task agent was told of those merged into it (rows ``merged_since`` returned): none is told again.

        Written once the message that told of them was taken: a start
        that failed before it leaves them to be told with the next.
        """
        wanted = [int(item) for item in event_ids]
        if not wanted:
            return

        def work(conn: sqlite3.Connection) -> None:
            for event_id in wanted:
                row = conn.execute(
                    "SELECT payload FROM agent_events WHERE id = ? AND type = 'merged'", (event_id,)
                ).fetchone()
                if row is None:
                    continue
                said = _load(row["payload"])
                if said.get("told"):
                    continue
                said["told"] = True
                conn.execute("UPDATE agent_events SET payload = ? WHERE id = ?", (_dump(said), event_id))

        await self.run(work)

    async def recall_agent(
        self, session_id: str, *, by: str = "user", into: dict[str, Any] | None = None, now: float | None = None,
        seat: str | None = None,
    ) -> tuple[Session | None, Agent | None, bool]:
        """Recall a shelved task agent: it takes work again. Returns the session it works in, itself, and whether it was recalled.

        By the session it works in (``Agent.session_id``); raises
        ``ValueError("not_recallable")`` for any other session, and for
        a kind that is never shelved. A leader the user dismissed is
        recalled to lead its project again and nothing else (a session
        of that project and kind, where ``into`` is given), and not
        while another leads it: ``ValueError("leader_there")``. One that takes work as it stands
        (not shelved, or with a commission under way) is returned as it
        is, with False. ``(None, None, False)`` for a session that is
        not on record.

        Without ``into`` it goes on in the session it has: what was
        said there is gone on with while it is kept. With ``into`` it is
        given a new session, which it works in from here on, and the
        one it had stays on record as it is and takes no more work
        (under another name: the task agent's goes with it). ``into``
        are columns of the new session: ``kind``, ``project``,
        ``workdir``, ``seat`` and ``parent_id`` (the leader that made
        it, where it stays that leader's member). ``seat`` is the seat
        the session it goes on in has from here on, where that is
        another than it had (``SEATS``): the project's directory may be
        another member's by now. Its card, with who wrote each line,
        and its preset go with it; which model it is sent to is for
        whoever calls this to settle anew. Raises
        ``ValueError("tree_not_landed")`` then while a git worktree of
        the session it had holds work that is not landed: that goes
        back to that session to be merged, and it would take none.
        And ``ValueError("at_work")`` while a commission is under way
        in a copy made of that session: the copy is on the board under
        it, and would be off it with the session its task agent left.

        Looked at and written in one transaction. On record with the
        task agent, and with the commission last filed in the session
        it had where there is one.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        if by not in PRESET_CHANGERS:
            raise ValueError(f"unknown recaller of a task agent {by!r}")
        given = dict(into) if into is not None else None
        if given is not None:
            unknown = set(given) - {"kind", "project", "workdir", "seat", "parent_id"}
            if unknown:
                raise ValueError(f"not what a recalled task agent's session is given: {sorted(unknown)}")
            if given.get("kind") not in AGENT_KINDS:
                raise ValueError(f"unknown kind of a recalled task agent's session {given.get('kind')!r}")
        if seat is not None and seat not in SEATS:
            raise ValueError(f"unknown seat of a recalled task agent's session {seat!r}")
        if seat is not None and given is not None:
            # (The seat of a new session is among what it is given.)
            raise ValueError("a seat is for the session a recalled task agent goes on in, not for a new one")
        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def work(conn: sqlite3.Connection) -> tuple[Session | None, Agent | None, bool]:
            at = self._clock() if now is None else now
            session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())
            if session is None:
                return None, None, False
            agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (session.agent_id,)).fetchone())
            if session.kind not in AGENT_KINDS or agent is None or agent.session_id != session.id:
                raise ValueError("not_recallable")
            if given is not None and (
                (given.get("kind") == "project") != (session.kind == "project")
                or (session.kind == "project" and given.get("project") != session.project)
                or (given.get("kind") == SESSION_KIND_DIALOGUE) != (session.kind == SESSION_KIND_DIALOGUE)
                or (session.kind == SESSION_KIND_DIALOGUE and given.get("project") is not None)
            ):
                # A leader goes back to its project's lead and a dialogue session goes back to its
                # channel; neither can be moved across kinds or projects when recalled.
                raise ValueError("not_recallable")
            if self._under_way_in(conn, session.id) or not agent.shelved(session, at, lifetime):
                return session, agent, False
            if session.kind == "project" and conn.execute(
                _LEADER_OF + "AND s.id != ? LIMIT 1", (session.lanlan_name, session.project, session.id)
            ).fetchone():
                # Another leads its project by now: it is not recalled beside that one.
                raise ValueError("leader_there")
            noted = {"by": by, "from_session": session.id, "from_project": session.project}
            if given is None:
                conn.execute("UPDATE agents SET dismissed_at = NULL, recalled_at = ? WHERE id = ?", (at, agent.id))
                self._agent_event(
                    conn, agent.id, session.id, "recalled", {**noted, "session": session.id, "project": session.project}
                )
                self._event_of_session(
                    conn, session.id, "recalled", {"session": session.id, "to": session.id, "project": session.project, "by": by}
                )
                if seat is not None:
                    conn.execute("UPDATE sessions SET seat = ?, adhoc = 0 WHERE id = ?", (seat, session.id))
                    session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
                elif session.adhoc:
                    conn.execute("UPDATE sessions SET adhoc = 0 WHERE id = ?", (session.id,))
                    session = _session(conn.execute("SELECT * FROM sessions WHERE id = ?", (session.id,)).fetchone())
                return session, _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone()), True
            # (Nothing is under way in the session itself: looked at above.)
            if self._under_way_in(conn, session.id, copies=True):
                raise ValueError("at_work")
            marks = ", ".join("?" for _ in TREE_STATES_PENDING)
            if conn.execute(
                f"SELECT 1 FROM worktrees WHERE session_id = ? AND state IN ({marks}) LIMIT 1",
                (session.id, *sorted(TREE_STATES_PENDING)),
            ).fetchone():
                raise ValueError("tree_not_landed")
            # The name is the task agent's: the session it leaves gives it up (and any ad-hoc mark).
            conn.execute(
                "UPDATE sessions SET name = ?, adhoc = 0 WHERE id = ?",
                (self._free_name(conn, session.lanlan_name, f"{session.name} (past)"), session.id),
            )
            made = self._insert_session(
                conn,
                {
                    "name": agent.name,
                    "lanlan_name": session.lanlan_name,
                    "kind": given["kind"],
                    "project": given.get("project"),
                    "workdir": given.get("workdir"),
                    "seat": given.get("seat") or "",
                    "parent_id": given.get("parent_id"),
                    "preset": session.preset,
                    "agent_id": agent.id,
                    # Which model the user set it to goes with it, as its card does.
                    "model_set": session.model_set,
                    "created_at": at,
                    "last_active_at": at,
                    **{name: getattr(session, name) for name in sorted(_CARD_COLUMNS)},
                },
            )
            conn.execute(
                "UPDATE agents SET session_id = ?, dismissed_at = NULL, recalled_at = ? WHERE id = ?", (made.id, at, agent.id)
            )
            if session.kind == SESSION_KIND_DIALOGUE:
                conn.execute(
                    "UPDATE channel_bindings SET session_id = ?, updated_at = ? WHERE session_id = ?",
                    (made.id, at, session.id),
                )
            self._agent_event(conn, agent.id, made.id, "recalled", {**noted, "session": made.id, "project": made.project})
            self._event_of_session(
                conn, session.id, "recalled", {"session": session.id, "to": made.id, "project": made.project, "by": by}
            )
            return made, _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (agent.id,)).fetchone()), True

        return await self.run(work)

    # The sessions a task agent's work was done in: its own, and the copies made of them
    # (and of those), in which a commission of one may have been carried on.
    _SESSIONS_OF_AGENT = growth.SESSIONS_OF_AGENT

    async def past_of(self, session_id: str, *, limit: int, skip: str = "") -> list[Commission]:
        """Return the commissions the task agent of a session finished last, the latest first; none for one that has none.

        Hers, over (``ENDED_STATUSES``), in any of its sessions and the
        copies made of them: what it is told of itself where it starts
        in a conversation that holds nothing of them. ``skip`` is a
        commission left out (the one that starts). One that was over
        before it was begun (stopped as it waited, or never started) is
        none it did, and is left out.
        """
        if limit <= 0:
            return []

        def work(conn: sqlite3.Connection) -> list[Commission]:
            owner = conn.execute("SELECT agent_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if owner is None or not owner["agent_id"]:
                return []
            rows = conn.execute(
                self._SESSIONS_OF_AGENT + "SELECT c.* FROM commissions c WHERE c.session_id IN (SELECT id FROM mine) "
                f"AND c.parent_id IS NULL AND c.id != ? AND c.status IN ({_ENDED_MARKS}) AND c.started_at IS NOT NULL "
                "ORDER BY COALESCE(c.ended_at, c.updated_at) DESC, c.rowid DESC LIMIT ?",
                (owner["agent_id"], skip, *sorted(ENDED_STATUSES), int(limit)),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item is not None]

        return await self.run(work)

    async def library(
        self,
        *,
        lanlan_name: str | None = None,
        project: str | None = None,
        loose: bool = False,
        limit: int = 50,
        offset: int = 0,
        now: float | None = None,
    ) -> tuple[list[ShelvedRow], int]:
        """Return the task agents that take no work, the one shelved last first, and how many there are in all.

        Those the user dismissed, and those whose last commission was
        over long ago (``Agent.shelved``), with nothing under way: the
        ones ``recall_agent`` recalls. Of every character unless
        ``lanlan_name`` names one. The members of ``project`` when one
        is named, and a leader of it the user dismissed; those of one
        commission that belong to no project
        with ``loose``; all of both otherwise. ``limit`` of them from
        ``offset`` on. One transaction.
        """
        from config.nekopower_settings import SESSION_ADHOC_MEMBER_LIFETIME_HOURS, SESSION_SINGLE_LIFETIME_DAYS

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0
        adhoc_lifetime = min(lifetime, max(0.0, float(SESSION_ADHOC_MEMBER_LIFETIME_HOURS) * 3600.0))
        clauses: list[str] = []
        params: list[Any] = []
        if lanlan_name is not None:
            clauses.append("s.lanlan_name = ?")
            params.append(lanlan_name)
        if project is not None:
            clauses.append("s.kind IN ('line', 'project') AND s.project = ?")
            params.append(project)
        elif loose:
            clauses.append("s.kind IN ('single', 'dialogue')")
        else:
            clauses.append("s.kind IN ('line', 'single', 'project', 'dialogue')")
        marks = ", ".join("?" for _ in UNDER_WAY_STATUSES)

        def work(conn: sqlite3.Connection) -> tuple[list[ShelvedRow], int]:
            at = self._clock() if now is None else now
            lifetime_expr = "CASE WHEN s.kind = 'line' AND s.adhoc != 0 THEN ? ELSE ? END"
            source = (
                "FROM agents a JOIN sessions s ON s.id = a.session_id WHERE " + " AND ".join(clauses) + " "
                f"AND NOT EXISTS (SELECT 1 FROM commissions c WHERE c.session_id = s.id AND c.status IN ({marks})) "
                # (Leaders and dialogue channel sessions are listed only once explicitly dismissed, never for idleness.)
                "AND (a.dismissed_at IS NOT NULL OR "
                f"(s.kind NOT IN ('project', 'dialogue') AND ? - MAX(s.last_active_at, COALESCE(a.recalled_at, 0)) >= {lifetime_expr}))"
            )
            given = [*params, *sorted(UNDER_WAY_STATUSES), at, adhoc_lifetime, lifetime]
            total = int(conn.execute(f"SELECT COUNT(*) AS found {source}", given).fetchone()["found"])
            rows = conn.execute(
                f"SELECT s.*, a.id AS of_agent {source} "
                # By when each was shelved: dismissed, or out of use for the lifetime (counted from
                # when it was last recalled, where that was later than its last commission).
                f"ORDER BY COALESCE(a.dismissed_at, MAX(s.last_active_at, COALESCE(a.recalled_at, 0)) + {lifetime_expr}) DESC, "
                "s.rowid DESC LIMIT ? OFFSET ?",
                [*given, adhoc_lifetime, lifetime, max(int(limit), 0), max(int(offset), 0)],
            ).fetchall()
            found: list[ShelvedRow] = []
            for row in rows:
                session = _session(row)
                agent = _agent(conn.execute("SELECT * FROM agents WHERE id = ?", (row["of_agent"],)).fetchone())
                if session is None or agent is None:
                    continue
                done = conn.execute(
                    self._SESSIONS_OF_AGENT + "SELECT COUNT(*) AS done FROM commissions "
                    "WHERE session_id IN (SELECT id FROM mine) AND parent_id IS NULL AND status = 'done'",
                    (agent.id,),
                ).fetchone()
                effective_lifetime = session_idle_lifetime(session, lifetime)
                found.append(
                    ShelvedRow(
                        agent=agent,
                        session=session,
                        shelved="dismissed" if agent.dismissed_at is not None else "idle",
                        since=float(
                            agent.dismissed_at
                            if agent.dismissed_at is not None
                            else max(session.last_active_at, agent.recalled_at or 0.0) + effective_lifetime
                        ),
                        done=int(done["done"]),
                        counted=growth.read_done(conn, agent.id),
                    )
                )
            return found, total

        return await self.run(work)

    async def resume(
        self, session_id: str, *, limit: int = 30, before: int | None = None, events: int = 50
    ) -> dict[str, Any] | None:
        """Return what a task agent has done, put together from what is on record of it; None for a session with none.

        By any session of it. ``{"agent", "session", "shelved", "sessions",
        "counts", "usage", "projects", "jobs", "next", "more",
        "events", "growth"}``: the task agent and the session it works in; all
        its sessions, the newest first; how many of her commissions it
        was given by how they stand (``counts``, by status); what its
        sessions used; the projects those commissions were of, the one
        last worked for first, each with when it was first and last
        worked for and how many were done of how many; the commissions
        themselves, the newest first, ``limit`` of them that were filed
        before ``before`` (the ``next`` of the page before; None for the
        first), with ``more`` saying whether older ones are left; and
        what is on record of the task agent itself (``agent_events``),
        the newest first, ``events`` at most; and how far it has come
        and how it works (``growth.read_growth``).

        Its commissions are hers that were worked on in its sessions
        and in the copies made of them: not those of the task agents it
        started, which are part of the commission they were started
        for. Nothing is asked of a model, and nothing is written. One
        transaction: what is handed back fits together.
        """
        from config.nekopower_settings import SESSION_SINGLE_LIFETIME_DAYS

        lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0
        mine = self._SESSIONS_OF_AGENT
        theirs = "FROM commissions c WHERE c.session_id IN (SELECT id FROM mine) AND c.parent_id IS NULL"

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            agent = _agent(
                conn.execute(
                    "SELECT a.* FROM agents a JOIN sessions s ON s.agent_id = a.id WHERE s.id = ?", (session_id,)
                ).fetchone()
            )
            if agent is None:
                return None
            sessions = [
                item
                for item in (
                    _session(row)
                    for row in conn.execute(
                        "SELECT * FROM sessions WHERE agent_id = ? ORDER BY created_at DESC, rowid DESC", (agent.id,)
                    ).fetchall()
                )
                if item is not None
            ]
            counts = {
                str(row["status"]): int(row["found"])
                for row in conn.execute(f"{mine}SELECT c.status, COUNT(*) AS found {theirs} GROUP BY c.status", (agent.id,))
            }
            used = conn.execute(
                mine + "SELECT " + ", ".join(f"COALESCE(SUM({name}), 0) AS {name}" for name in _USAGE_COLUMNS)
                + " FROM sessions WHERE id IN (SELECT id FROM mine)",
                (agent.id,),
            ).fetchone()
            projects = [
                {
                    "project": row["project"] or None,
                    "first_at": row["first_at"],
                    "last_at": row["last_at"],
                    "done": int(row["done"] or 0),
                    "commissions": int(row["found"]),
                }
                for row in conn.execute(
                    f"{mine}SELECT COALESCE(c.project, '') AS project, MIN(c.created_at) AS first_at, "
                    "MAX(COALESCE(c.ended_at, c.updated_at)) AS last_at, SUM(c.status = 'done') AS done, COUNT(*) AS found "
                    f"{theirs} GROUP BY COALESCE(c.project, '') ORDER BY last_at DESC",
                    (agent.id,),
                )
            ]
            page = max(int(limit), 0)
            rows = conn.execute(
                f"{mine}SELECT c.*, c.rowid AS number {theirs} AND (? IS NULL OR c.rowid < ?) "
                "ORDER BY c.rowid DESC LIMIT ?",
                (agent.id, before, before, page + 1),
            ).fetchall()
            jobs = [item for item in (_commission(row) for row in rows[:page]) if item is not None]
            noted = [
                {
                    "at": row["ts"],
                    "kind": row["type"],
                    "session_id": row["session_id"],
                    "detail": _load(row["payload"]),
                }
                for row in conn.execute(
                    "SELECT session_id, ts, type, payload FROM agent_events WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
                    (agent.id, max(int(events), 0)),
                )
            ]
            current = next((item for item in sessions if item.id == agent.session_id), None)
            return {
                "agent": agent,
                "session": current,
                # How it stands as one that takes work (``SHELVED``), read with the rest.
                "shelved": (
                    ""
                    if current is None or self._under_way_in(conn, current.id)
                    else self._shelved(conn, current, self._clock(), lifetime)
                ),
                "sessions": sessions,
                "counts": counts,
                "usage": {name: int(used[name]) for name in _USAGE_COLUMNS},
                "projects": projects,
                "jobs": jobs,
                "next": int(rows[page - 1]["number"]) if page and len(rows) >= page else None,
                "more": len(rows) > page,
                "events": noted,
                "growth": growth.read_growth(
                    conn, agent.id, created_at=agent.created_at, now=self._clock(),
                    preset=current.preset if current is not None else "",
                ),
            }

        return await self.run(work)

    async def resting_in(self, session_id: str) -> Commission | None:
        """Return the commission that rests in a session, the one that came to rest last; None when none does."""

        def work(conn: sqlite3.Connection) -> Commission | None:
            return _commission(
                conn.execute(
                    "SELECT * FROM commissions WHERE session_id = ? AND status = 'working' "
                    "AND resting_since IS NOT NULL ORDER BY resting_since DESC, rowid DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
            )

        return await self.run(work)

    # -- resting, messages and wake requests ------------------------------

    async def rest(self, commission_id: str) -> Resting | None:
        """Let a commission rest if something it asked for is still to wake it; return until when, and since when.

        Looked at and written together: only a commission that is
        ``working`` and has a wake request of its own pending rests, and
        one whose last request was carried out, or dropped, just now does
        not (None: the caller ends it as a run without a report is ended).
        From here on it waits for that request with nobody at work on it;
        see ``Commission.resting_since``.
        """

        def work(conn: sqlite3.Connection) -> Resting | None:
            row = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if row is None or row["status"] != "working":
                return None
            due = conn.execute(
                "SELECT MIN(due_at) AS due FROM wake_requests WHERE commission_id = ? AND status = 'pending'",
                (commission_id,),
            ).fetchone()
            if due is None or due["due"] is None:
                return None
            now = self._clock()
            conn.execute(
                "UPDATE commissions SET resting_since = ?, updated_at = ? WHERE id = ?", (now, now, commission_id)
            )
            self._event(conn, commission_id, "resting", {"until": float(due["due"])})
            return Resting(float(due["due"]), now)

        return await self.run(work)

    async def rest_over(self, commission_id: str, since: float) -> bool:
        """Take back that a commission rests since ``since``: it was given more work as that was written down.

        Only the rest that was written then: one it came to later, after
        the run that work started, stays. Returns whether it was taken
        back.
        """

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                "UPDATE commissions SET resting_since = NULL, updated_at = ? "
                "WHERE id = ? AND status = 'working' AND resting_since = ?",
                (self._clock(), commission_id, float(since)),
            )
            if not cursor.rowcount:
                return False
            self._event(conn, commission_id, "rest_over", {"since": float(since)})
            return True

        return await self.run(work)

    def _message_insert(self, conn: sqlite3.Connection, values: dict[str, Any]) -> Message:
        row: dict[str, Any] = {name: None for name in _MESSAGE_COLUMNS}
        row.update(kind="note", depth=1, notify_when_done=0, status="queued", status_reason="", created_at=self._clock())
        row.update(values)
        row["body_hash"] = body_hash(row["body"])
        row["notify_when_done"] = 1 if row["notify_when_done"] else 0
        if row["kind"] not in MESSAGE_KINDS:
            raise ValueError(f"unknown message kind {row['kind']!r}")
        columns = [name for name in _MESSAGE_COLUMNS if name != "id"]
        cursor = conn.execute(
            f"INSERT INTO messages ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [row[name] for name in columns],
        )
        message = _message(conn.execute("SELECT * FROM messages WHERE id = ?", (cursor.lastrowid,)).fetchone())
        assert message is not None
        return message

    def _wake_insert(self, conn: sqlite3.Connection, values: dict[str, Any]) -> WakeRequest:
        now = self._clock()
        row: dict[str, Any] = {name: None for name in _WAKE_COLUMNS}
        row.update(note="", due_at=now, status="pending", status_reason="", depth=0, created_at=now)
        row.update(values)
        if row["reason"] not in WAKE_REASONS:
            raise ValueError(f"unknown wake reason {row['reason']!r}")
        columns = [name for name in _WAKE_COLUMNS if name != "id"]
        cursor = conn.execute(
            f"INSERT INTO wake_requests ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [row[name] for name in columns],
        )
        wake = _wake(conn.execute("SELECT * FROM wake_requests WHERE id = ?", (cursor.lastrowid,)).fetchone())
        assert wake is not None
        return wake

    async def message_add(
        self,
        *,
        from_session: str,
        from_commission: str | None,
        to_session: str,
        body: str,
        depth: int,
        notify_when_done: bool,
        notice_after: float,
        limits: MessageLimits,
        forbid_tainted_sender: bool = False,
        require_target: bool = False,
    ) -> tuple[Message | None, str, float]:
        """Put a note of one session for another on record, to be handed over; ``(message, refusal, wait)``.

        Written first and handed over afterwards (``wake_requests`` gets
        the row that has it handed over, due now), as a report is. What
        one session may write is counted here, from what is on record,
        so it is counted the same after the host was started anew:
        ``refusal`` is ``"over"`` (the commission that writes is not
        under way any more: it was stopped while this was on its way, and
        what it wrote would start work after the stop), ``"same"`` (these
        words went to that session a moment ago, and are sent once), ``"too_soon"`` (``wait`` says how
        many seconds are left), ``"too_many"`` (this session wrote its
        share for the hour; ``wait`` again), ``"queue_full"`` (too much
        waits for that session already), or empty with the message.

        With ``notify_when_done`` the sending commission is woken when the
        turn the note begins is over, or after ``notice_after`` seconds
        without that: the second is written here, as a wake request of
        the commission's own, and dropped when the first comes.
        """

        def work(conn: sqlite3.Connection) -> tuple[Message | None, str, float]:
            now = self._clock()
            if require_target and conn.execute(
                "SELECT 1 FROM sessions WHERE id = ? LIMIT 1",
                (to_session,),
            ).fetchone() is None:
                return None, "unknown", 0.0
            if from_commission is not None:
                # As it stands now, in this transaction, and not as it stood
                # when the call came in.
                writer = conn.execute(
                    "SELECT status, origin_trust_tier FROM commissions WHERE id = ?",
                    (from_commission,),
                ).fetchone()
                if writer is None or writer["status"] not in ("working", "waiting_user"):
                    return None, "over", 0.0
                if forbid_tainted_sender and str(writer["origin_trust_tier"] or "T0") not in ("T0", "T1"):
                    return None, "tainted", 0.0
            if forbid_tainted_sender and self._session_is_tainted_conn(conn, from_session):
                return None, "tainted", 0.0
            digest = body_hash(body)
            # What counts against a note is what was written in the time
            # before it. A note with a later time than now was written
            # before the clock of the computer was set back. Set back by a
            # little, the note is of a moment ago and counts as that: each
            # of these looks as far ahead as it looks back. Set back by
            # more, it is left out: counted, it would keep its session
            # from writing for as long as the clock was set back by.
            same = conn.execute(
                "SELECT 1 FROM messages WHERE from_session = ? AND to_session = ? AND kind = 'note' "
                "AND body_hash = ? AND created_at >= ? AND created_at <= ? AND status != 'void' LIMIT 1",
                (from_session, to_session, digest, now - limits.dedup_seconds, now + limits.dedup_seconds),
            ).fetchone()
            if same is not None:
                return None, "same", 0.0
            last = conn.execute(
                "SELECT MAX(created_at) AS at FROM messages WHERE from_session = ? AND to_session = ? "
                "AND kind = 'note' AND created_at <= ?",
                (from_session, to_session, now + limits.target_interval),
            ).fetchone()
            if last is not None and last["at"] is not None and now - last["at"] < limits.target_interval:
                # (Never longer than the whole of it: a note of a time to
                # come is no further back than now.)
                return None, "too_soon", min(limits.target_interval, limits.target_interval - (now - last["at"]))
            # (The questions it asked are counted apart: ``ask_add``.)
            wait = _hour_used(conn, from_session, "note", now, limits.per_hour)
            if wait is not None:
                return None, "too_many", wait
            # The notes that wait, and not what else waits for the session
            # (word that a turn is over is a message too).
            waiting = conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE to_session = ? AND status = 'queued' AND kind = 'note'",
                (to_session,),
            ).fetchone()
            if waiting is not None and waiting["n"] >= limits.queue_max:
                return None, "queue_full", 0.0
            message = self._message_insert(
                conn,
                {
                    "from_session": from_session,
                    "from_commission": from_commission,
                    "to_session": to_session,
                    "kind": "note",
                    "body": body,
                    "depth": int(depth),
                    "notify_when_done": notify_when_done,
                    "created_at": now,
                },
            )
            # With what hands it over, in this transaction: a stop of
            # everything drops the notes by the numbers of these
            # (``notes_mark``), a note and what hands it over together.
            written.append(
                self._wake_insert(
                    conn,
                    {
                        "session_id": to_session,
                        "reason": "message",
                        "message_id": message.id,
                        "depth": int(depth),
                        "due_at": now,
                        "created_at": now,
                    },
                ).id
            )
            if notify_when_done and from_commission:
                self._wake_insert(
                    conn,
                    {
                        "session_id": from_session,
                        "commission_id": from_commission,
                        "reason": "notice_expiry",
                        "message_id": message.id,
                        "due_at": now + notice_after,
                        "created_at": now,
                    },
                )
            if from_commission:
                self._event(
                    conn,
                    from_commission,
                    "message_sent",
                    {"message_id": message.id, "to_session": to_session, "notify_when_done": bool(notify_when_done)},
                )
            return message, "", 0.0

        written: list[int] = []

        def on_record(result: tuple[Message | None, str, float]) -> None:
            # On record now (a transaction that failed wrote nothing, and
            # its number is given out again): a stop from here on drops it.
            # Noted on the ledger's thread, as soon as it is written:
            # whoever asked for the note may have been cancelled meanwhile,
            # and the note is written all the same.
            if written and result[0] is not None:
                self._notes_high = max(self._notes_high or 0, written[-1])
                try:
                    # And whoever hands notes over is told, likewise without
                    # the one that asked for it.
                    loop.call_soon_threadsafe(self._note_written)
                except RuntimeError:
                    pass  # The loop is gone: nobody is left to hand anything over.

        loop = asyncio.get_running_loop()
        return await self.run(work, written=on_record)

    async def ask_add(
        self,
        *,
        from_session: str,
        from_commission: str,
        to_session: str,
        body: str,
        asks_per_hour: int,
    ) -> tuple[Message | None, str, float]:
        """Put on record that a session asks another a question; ``(message, refusal, wait)``.

        Counted from what is on record, as a note is (``message_add``), and
        apart from the notes: ``refusal`` is ``"over"`` (the commission
        that asks is not under way any more), ``"too_many_asks"`` (it
        asked ``asks_per_hour`` questions within the hour), or empty with
        the message; ``wait`` says how many seconds are left. Written as
        delivered: nothing hands it over, a copy of the other session
        answers it (``TaskAgentManager._cb_session_ask``).
        """

        def work(conn: sqlite3.Connection) -> tuple[Message | None, str, float]:
            now = self._clock()
            writer = conn.execute("SELECT status FROM commissions WHERE id = ?", (from_commission,)).fetchone()
            if writer is None or writer["status"] not in ("working", "waiting_user"):
                return None, "over", 0.0
            wait = _hour_used(conn, from_session, "ask", now, asks_per_hour)
            if wait is not None:
                return None, "too_many_asks", wait
            message = self._message_insert(
                conn,
                {
                    "from_session": from_session,
                    "from_commission": from_commission,
                    "to_session": to_session,
                    "kind": "ask",
                    "body": body,
                    "status": "delivered",
                    "created_at": now,
                    "delivered_at": now,
                },
            )
            self._event(conn, from_commission, "session_asked", {"message_id": message.id, "to_session": to_session})
            return message, "", 0.0

        return await self.run(work)

    async def message_void(self, message_id: int, reason: str) -> None:
        """Put on record that a message comes to nothing (a question that was not asked after all)."""
        await self.run(
            lambda conn: conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE id = ?", (str(reason), int(message_id))
            )
        )

    async def message_get(self, message_id: int) -> Message | None:
        return await self.run(
            lambda conn: _message(conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone())
        )

    async def messages_opening(self, commission_id: str) -> list[Message]:
        """Return the notes a commission was filed for, in the order they were written.

        A commission that is filed because a session was written to
        (``source`` ``"session"``) is about what was written: the notes
        that were handed to it as it was filed (``create_for_wakes``),
        which its first ``woken`` event names. What was handed to it
        later is not among them, whenever that was. Nor is a note that is
        its own no longer: one it never took (its opening message was
        refused, say) was put back and handed to another commission, and
        is not said again in this one.
        """

        def work(conn: sqlite3.Connection) -> list[Message]:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return []
            rows = conn.execute(
                "SELECT messages.* FROM messages JOIN wake_requests ON wake_requests.message_id = messages.id "
                f"WHERE wake_requests.id IN ({', '.join('?' for _ in ids)}) AND wake_requests.reason = 'message' "
                "AND messages.kind = 'note' AND messages.delivered_to = ? ORDER BY messages.id",
                [*ids, commission_id],
            ).fetchall()
            return [item for item in (_message(row) for row in rows) if item]

        return await self.run(work)

    async def turn_over(
        self,
        commission_id: str,
        *,
        word: Callable[[Message], str],
        state: str = "",
        taken: Iterable[int] = (),
        only: Iterable[int] | None = None,
    ) -> int:
        """Tell the senders who asked for it that the turn their notes began in a commission is over.

        For every note that was handed to the commission, whose sender
        asked to be told and was not yet: a ``done`` message from this
        commission's session to the sender's, with a wake request of the
        sending commission's own, due now; and the request that would
        have told the sender it waited in vain is dropped. A sender whose
        commission is over is told nothing. ``word`` words the message
        for one note; ``state`` says how the commission stood when the
        turn ended, and is kept with the request (its ``note``), since by
        the time it is handed over the commission may be at something
        else. ``taken`` are wake requests the session is known to have
        taken that could not be put on record as such when it took them:
        they are, here, before the notes are looked at, so that a note
        the turn did answer is told of. ``only`` are the wake requests
        whose notes the turn took, where the caller knows them: none
        but those is told of. A turn whose end could not be written when
        it came is then told of later with its own notes alone, and
        takes none of a turn that came after it; nor does a later turn,
        written first, take its. Returns how many were written. No model
        is called for any of it.
        """

        confirmed = [int(item) for item in taken]
        among = None if only is None else sorted({int(item) for item in only})

        def work(conn: sqlite3.Connection) -> int:
            now = self._clock()
            if confirmed:
                self._taken(conn, confirmed, now)
            # (With none of them given, the list is empty, and no note is among them.)
            of_these = "" if among is None else f" AND wake_requests.id IN ({', '.join('?' for _ in among)})"
            asked = [commission_id, *(among or ())]
            # Those its session took. A note that was handed over and is
            # still on its way (steered in after the run's last request,
            # say) was not answered by this turn: it is told of when the
            # turn that takes it is over, or put back with the session.
            rows = conn.execute(
                "SELECT * FROM messages WHERE delivered_to = ? AND notify_when_done = 1 "
                "AND notified_at IS NULL AND kind = 'note' AND EXISTS ("
                "SELECT 1 FROM wake_requests WHERE wake_requests.message_id = messages.id "
                "AND wake_requests.reason = 'message' AND wake_requests.status = 'fired' "
                f"AND wake_requests.taken_at IS NOT NULL{of_these}) ORDER BY id",
                asked,
            ).fetchall()
            written = 0
            for row in rows:
                note = _message(row)
                assert note is not None
                conn.execute("UPDATE messages SET notified_at = ? WHERE id = ?", (now, note.id))
                # The word that it waited in vain is not said any more: not
                # one that waits, nor one that is on its way to the sender
                # and may yet be put back (said after this, it would be
                # wrong; taken already, the note counts as answered above).
                conn.execute(
                    "UPDATE wake_requests SET status = 'void', status_reason = 'word of it came' "
                    "WHERE message_id = ? AND reason = 'notice_expiry' "
                    "AND (status = 'pending' OR (status = 'fired' AND taken_at IS NULL))",
                    (note.id,),
                )
                sender = (
                    conn.execute("SELECT status FROM commissions WHERE id = ?", (note.from_commission,)).fetchone()
                    if note.from_commission
                    else None
                )
                if sender is None or sender["status"] not in ACTIVE_STATUSES - {"blocked"}:
                    continue
                notice = self._message_insert(
                    conn,
                    {
                        "from_session": note.to_session,
                        "from_commission": commission_id,
                        "to_session": note.from_session,
                        "kind": "done",
                        "body": word(note),
                        "depth": note.depth,
                    },
                )
                self._wake_insert(
                    conn,
                    {
                        "session_id": note.from_session,
                        "commission_id": note.from_commission,
                        "reason": "message",
                        "message_id": notice.id,
                        "note": state,
                    },
                )
                written += 1
            return written

        return await self.run(work)

    async def wake_add(
        self,
        *,
        session_id: str,
        commission_id: str,
        note: str,
        due_at: float,
        depth: int = 0,
        pending_max: int,
        daily_max: int,
    ) -> tuple[WakeRequest | None, str]:
        """Put on record that a commission asked to be woken at a time; ``(request, refusal)``.

        ``refusal`` is ``"too_many_pending"`` when the session has
        ``pending_max`` such times set already, ``"daily_limit"`` when it
        was woken at its own asking, or is to be, ``daily_max`` times
        within a day, ``"over"`` when the commission is not under way; or
        empty with the request. Counted here, from what is on record.
        """

        def work(conn: sqlite3.Connection) -> tuple[WakeRequest | None, str]:
            now = self._clock()
            row = conn.execute("SELECT status FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            if row is None or row["status"] not in ("working", "waiting_user"):
                return None, "over"
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND reason = 'timer' AND status = 'pending'",
                (session_id,),
            ).fetchone()
            if pending["n"] >= pending_max:
                return None, "too_many_pending"
            fired = conn.execute(
                "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND reason = 'timer' "
                "AND status = 'fired' AND fired_at >= ?",
                (session_id, now - 86400.0),
            ).fetchone()
            if fired["n"] + pending["n"] >= daily_max:
                return None, "daily_limit"
            wake = self._wake_insert(
                conn,
                {
                    "session_id": session_id,
                    "commission_id": commission_id,
                    "reason": "timer",
                    "note": note,
                    "due_at": float(due_at),
                    "depth": int(depth),
                },
            )
            self._event(conn, commission_id, "wake_set", {"wake_id": wake.id, "due_at": wake.due_at, "note": note})
            return wake, ""

        def on_record(result: tuple[WakeRequest | None, str]) -> None:
            # Whoever hands over what is due is told as soon as the time is
            # on record, as for a note (``message_add``): not by whoever
            # asked for it, who may have been cancelled meanwhile (a tool
            # call of dsh that timed out) while the time was written all
            # the same.
            if result[0] is not None:
                try:
                    loop.call_soon_threadsafe(self._note_written)
                except RuntimeError:
                    pass  # The loop is gone: nobody is left to hand anything over.

        loop = asyncio.get_running_loop()
        return await self.run(work, written=on_record)

    async def wakes_next_due(self, *, after: float | None = None) -> float | None:
        """Return when the first pending wake request is due, or None when none is pending.

        With ``after``, the first that is due later than that: what is due
        already and kept back (its session waits for the user, say) does
        not stand in front of what is still to come.
        """

        def work(conn: sqlite3.Connection) -> float | None:
            if after is None:
                row = conn.execute("SELECT MIN(due_at) AS due FROM wake_requests WHERE status = 'pending'").fetchone()
            else:
                row = conn.execute(
                    "SELECT MIN(due_at) AS due FROM wake_requests WHERE status = 'pending' AND due_at > ?", (after,)
                ).fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)

    async def wakes_due(
        self, *, due_by: float, limit: int = 1000, after: tuple[float, int] | None = None
    ) -> list[WakeRequest]:
        """Return the pending wake requests due by a time, the first due first, ``limit`` at most.

        With ``after`` (when the last one of the rows before was due, and
        its id), those that follow it: for reading on where there are
        more than ``limit``.
        """

        def work(conn: sqlite3.Connection) -> list[WakeRequest]:
            if after is None:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE status = 'pending' AND due_at <= ? ORDER BY due_at, id LIMIT ?",
                    (due_by, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE status = 'pending' AND due_at <= ? "
                    "AND (due_at > ? OR (due_at = ? AND id > ?)) ORDER BY due_at, id LIMIT ?",
                    (due_by, float(after[0]), float(after[0]), int(after[1]), int(limit)),
                ).fetchall()
            return [item for item in (_wake(row) for row in rows) if item]

        return await self.run(work)

    async def wakes_pending(
        self, *, commission_id: str | None = None, session_id: str | None = None
    ) -> list[WakeRequest]:
        """Return the pending wake requests of a commission's own, or of everything for a session; the first due first."""

        def work(conn: sqlite3.Connection) -> list[WakeRequest]:
            if commission_id is not None:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE commission_id = ? AND status = 'pending' ORDER BY due_at, id",
                    (commission_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM wake_requests WHERE session_id = ? AND status = 'pending' ORDER BY due_at, id",
                    (session_id,),
                ).fetchall()
            return [item for item in (_wake(row) for row in rows) if item]

        return await self.run(work)

    async def messages_of(self, wake_ids: Iterable[int]) -> dict[int, Message]:
        """Return the messages that wake requests are to hand over, by the id of the request."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return {}

        def work(conn: sqlite3.Connection) -> dict[int, Message]:
            rows = conn.execute(
                "SELECT wake_requests.id AS wake_id, messages.* FROM wake_requests "
                "JOIN messages ON messages.id = wake_requests.message_id "
                f"WHERE wake_requests.id IN ({', '.join('?' for _ in ids)})",
                ids,
            ).fetchall()
            found: dict[int, Message] = {}
            for row in rows:
                message = _message(row)
                if message is not None:
                    found[int(row["wake_id"])] = message
            return found

        return await self.run(work)

    def _fire(self, conn: sqlite3.Connection, ids: list[int], into: str) -> list[int]:
        """Put the pending ones of some wake requests on record as handed to a commission; returns which."""
        if not ids:
            return []
        now = self._clock()
        # Counted apart from when it was (``fired_at``, which the counts of
        # a day go by): what was handed over before a given moment is told
        # from what was handed over since by this (``fired_mark``),
        # whatever the clock of the computer does in between.
        order = self._fired_high = self._fired_high + 1
        marks = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' ORDER BY id", ids
        ).fetchall()
        fired: list[int] = []
        for row in rows:
            if row["reason"] == "message" and row["message_id"] is not None:
                note = conn.execute(
                    "SELECT status, status_reason FROM messages WHERE id = ?", (row["message_id"],)
                ).fetchone()
                if note is None or note["status"] == "void":
                    # What it was to hand over was dropped (by a stop of
                    # everything, say): it goes with it, and hands nothing over.
                    conn.execute(
                        "UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id = ?",
                        (note["status_reason"] if note is not None else "its note is gone", row["id"]),
                    )
                    continue
            conn.execute(
                "UPDATE wake_requests SET status = 'fired', fired_at = ?, fired_order = ?, fired_into = ? WHERE id = ?",
                (now, order, into, row["id"]),
            )
            fired.append(int(row["id"]))
            if row["message_id"] is None:
                continue
            if row["reason"] == "message":
                conn.execute(
                    "UPDATE messages SET status = 'delivered', delivered_at = ?, delivered_to = ? "
                    "WHERE id = ? AND status = 'queued'",
                    (now, into, row["message_id"]),
                )
        if fired:
            self._event(conn, into, "woken", {"wake_ids": fired})
        return fired

    async def wakes_fire(self, wake_ids: Iterable[int], *, into: str) -> list[int]:
        """Put on record that wake requests were carried out: what they bring was handed to a commission.

        Only those still pending (returned): one that was dropped
        meanwhile, by a stop, stays dropped. A message one of them was to
        hand over is ``delivered``, to that commission. One that tells a
        sender it waited in vain marks the note as answered for, so the
        turn it began, ending late, tells nothing more.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return []
        return await self.run(lambda conn: self._fire(conn, ids, into))

    async def wakes_complete_dialogue(self, wake_ids: Iterable[int], *, session_id: str) -> list[int]:
        """Atomically mark pending note wakes as fired and taken for a direct dialogue delivery.

        Unlike ``wakes_fire`` + ``wakes_taken``, dialogue note delivery does not create a
        commission (so no commission ``events`` row is emitted), yet it still transitions
        ``wake_requests`` out of ``pending`` (with ``taken_at`` set) and marks queued
        ``messages`` as ``delivered`` so ``wakes_due`` never re-delivers the same note.
        """
        ids = [int(item) for item in wake_ids]
        sid = str(session_id or "").strip()
        if not ids or not sid:
            return []

        def work(conn: sqlite3.Connection) -> list[int]:
            now = self._clock()
            order = self._fired_high = self._fired_high + 1
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT * FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' ORDER BY id",
                ids,
            ).fetchall()
            completed: list[int] = []
            for row in rows:
                if row["reason"] == "message" and row["message_id"] is not None:
                    note = conn.execute(
                        "SELECT status, status_reason FROM messages WHERE id = ?",
                        (row["message_id"],),
                    ).fetchone()
                    if note is None or note["status"] == "void":
                        conn.execute(
                            "UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id = ?",
                            (note["status_reason"] if note is not None else "its note is gone", row["id"]),
                        )
                        continue
                conn.execute(
                    "UPDATE wake_requests "
                    "SET status = 'fired', fired_at = ?, fired_order = ?, fired_into = ?, taken_at = ? "
                    "WHERE id = ?",
                    (now, order, sid, now, row["id"]),
                )
                completed.append(int(row["id"]))
                if row["message_id"] is not None and row["reason"] == "message":
                    conn.execute(
                        "UPDATE messages SET status = 'delivered', delivered_at = ?, delivered_to = ? "
                        "WHERE id = ? AND status = 'queued'",
                        (now, sid, row["message_id"]),
                    )
            return completed

        return await self.run(work)

    async def create_for_wakes(
        self, wake_ids: Iterable[int], *, wanted: Callable[[], bool] | None = None, **values: Any
    ) -> Commission | None:
        """File a commission for wake requests and put them on record as handed to it; None when nothing is filed.

        Together, or not at all: with the commission filed and its notes
        left pending (the second write failing), another would be filed
        for the same notes while the first waited for nobody. And where
        the requests were dropped meanwhile (everything was stopped),
        nothing is filed. Nor where ``wanted``, asked as the commission
        would be written, says it is wanted no longer (everything is being
        stopped, or the host is shutting down): the requests stay as they
        are.
        """
        unknown = set(values) - set(_COMMISSION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown commission fields: {sorted(unknown)}")
        ids = [int(item) for item in wake_ids]

        def work(conn: sqlite3.Connection) -> Commission | None:
            if not ids or (wanted is not None and not wanted()):
                return None
            marks = ", ".join("?" for _ in ids)
            pending = conn.execute(
                f"SELECT 1 FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' LIMIT 1", ids
            ).fetchone()
            if pending is None:
                return None
            commission = self._insert(conn, values)
            self._fire(conn, ids, commission.id)
            return commission

        commission = await self.run(work)
        if commission is not None:
            self._notify(commission, None)
        return commission

    def _unfire(self, conn: sqlite3.Connection, ids: list[int], stopped_upto: int | None, reason: str) -> None:
        """Make the wake requests among ``ids`` pending again that are on record as handed over and not as taken."""
        if not ids:
            return
        marks = ", ".join("?" for _ in ids)
        on_its_way = f"id IN ({marks}) AND status = 'fired' AND taken_at IS NULL"
        if stopped_upto is not None:
            upto = self._upto(stopped_upto)
            stopped = f"{on_its_way} AND commission_id IS NULL AND id <= ?"
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
                "WHERE status = 'delivered' AND kind = 'note' AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE {stopped} "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids, upto],
            )
            conn.execute(
                "UPDATE wake_requests SET status = 'void', status_reason = ?, "
                f"fired_at = NULL, fired_order = NULL, fired_into = NULL WHERE {stopped}",
                [reason, *ids, upto],
            )
        # What a commission asked for itself (a time it set, word of a note
        # it sent), where that commission is over meanwhile: dropped, as
        # what was still pending was when it ended. Made pending again, it
        # would be handed to the commission once more should the user take
        # it up again, as a wake of a round that is over.
        over = f"{on_its_way} AND commission_id IN (SELECT id FROM commissions WHERE status IN ({_ENDED_MARKS}))"
        conn.execute(
            "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND kind != 'note' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {over} AND message_id IS NOT NULL)",
            [COMMISSION_OVER_REASON, *ids, *sorted(ENDED_STATUSES)],
        )
        conn.execute(
            "UPDATE wake_requests SET status = 'void', status_reason = ?, "
            f"fired_at = NULL, fired_order = NULL, fired_into = NULL WHERE {over}",
            [COMMISSION_OVER_REASON, *ids, *sorted(ENDED_STATUSES)],
        )
        conn.execute(
            "UPDATE messages SET status = 'queued', delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {on_its_way} "
            "AND reason = 'message' AND message_id IS NOT NULL)",
            ids,
        )
        conn.execute(
            "UPDATE wake_requests SET status = 'pending', fired_at = NULL, fired_order = NULL, fired_into = NULL "
            f"WHERE {on_its_way}",
            ids,
        )

    async def wakes_unfire(self, wake_ids: Iterable[int], *, stopped_upto: int | None = None, reason: str = "") -> None:
        """Make wake requests pending again that were put on record as handed over and were not taken.

        Their text went into a session that closed before taking it, or
        the session could not take it after all. The message one of them
        was to hand over is queued again. They are handed over anew, to
        whatever their session is at by then; one whose commission is
        over meanwhile is dropped there. One that is on record as taken
        stays as it is: what a session has in its conversation is not
        handed over twice.

        A stop of everything drops the notes that wait. With
        ``stopped_upto`` (what ``notes_mark`` said when everything was last
        stopped), a note written by then is not made pending behind the
        stop's back: it is dropped, with ``reason``, as the stop would
        have dropped it had it still been waiting.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return
        await self.run(lambda conn: self._unfire(conn, ids, stopped_upto, reason))

    async def wakes_taken(self, wake_ids: Iterable[int]) -> None:
        """Put on record that what wake requests brought is in the conversation of the session it was handed to."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        await self.run(lambda conn: self._taken(conn, ids, self._clock()))

    @staticmethod
    def _taken(conn: sqlite3.Connection, ids: list[int], now: float) -> None:
        marks = ", ".join("?" for _ in ids)
        # A sender that has the word that it waited in vain is answered: the
        # note is, from here on, one its sender was told of. Not before: until
        # it has that word, the turn the note began may still end and tell it
        # what came of it instead.
        conn.execute(
            "UPDATE messages SET notified_at = ? WHERE notified_at IS NULL AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE id IN ({marks}) AND status = 'fired' "
            "AND taken_at IS NULL AND reason = 'notice_expiry' AND message_id IS NOT NULL)",
            [now, *ids],
        )
        conn.execute(
            f"UPDATE wake_requests SET taken_at = ? WHERE id IN ({marks}) AND status = 'fired' AND taken_at IS NULL",
            [now, *ids],
        )

    async def opening_wakes(self, commission_id: str) -> list[int]:
        """Return the wake requests a commission was filed for that are still its own: those its opening message brings."""

        def work(conn: sqlite3.Connection) -> list[int]:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return []
            rows = conn.execute(
                f"SELECT id FROM wake_requests WHERE id IN ({', '.join('?' for _ in ids)}) "
                "AND status = 'fired' AND fired_into = ? ORDER BY id",
                [*ids, commission_id],
            ).fetchall()
            return [int(row["id"]) for row in rows]

        return await self.run(work)

    async def opening_handed_on(self, commission_id: str) -> bool:
        """Whether a commission was filed for notes of which none is its own any more.

        They were put back and handed to another commission, or dropped:
        the commission, taken up again, is not told them a second time.
        """

        def work(conn: sqlite3.Connection) -> bool:
            ids = self._opening_wakes(conn, commission_id)
            if not ids:
                return False
            own = conn.execute(
                f"SELECT 1 FROM wake_requests WHERE id IN ({', '.join('?' for _ in ids)}) "
                "AND status = 'fired' AND fired_into = ? LIMIT 1",
                [*ids, commission_id],
            ).fetchone()
            return own is None

        return await self.run(work)

    def fired_mark(self) -> int:
        """Return a mark of all that is on record as handed over so far. Not blocking.

        What is handed over from here on is later than the mark, also
        where the clock was set back meanwhile (``_fire`` counts, and does
        not go by the time): asked as a commission ends, it tells what the
        commission was handed until then from what it is handed once it
        is taken up again.
        """
        return self._fired_high

    async def wakes_on_their_way(self, commission_id: str, by: int) -> list[int]:
        """Return the wake requests that are on record as handed to a commission and not as taken.

        Those handed over by ``by`` (a ``fired_mark``): what a commission
        was handed before it ended, and not what it is handed once it is
        taken up again.
        """

        def work(conn: sqlite3.Connection) -> list[int]:
            rows = conn.execute(
                "SELECT id FROM wake_requests WHERE fired_into = ? AND status = 'fired' AND taken_at IS NULL "
                "AND COALESCE(fired_order, 0) <= ? ORDER BY id",
                (commission_id, int(by)),
            ).fetchall()
            return [int(row["id"]) for row in rows]

        return await self.run(work)

    @staticmethod
    def _opening_wakes(conn: sqlite3.Connection, commission_id: str) -> list[int]:
        # What was handed to a commission as it was filed is what its first
        # ``woken`` event names.
        first = conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'woken' ORDER BY seq LIMIT 1",
            (commission_id,),
        ).fetchone()
        named = _load(first["payload"]).get("wake_ids") if first is not None else None
        return [int(item) for item in named or [] if isinstance(item, int) and not isinstance(item, bool)]

    async def wakes_void(self, wake_ids: Iterable[int], reason: str) -> None:
        """Drop pending wake requests, and the messages they were to hand over, with the reason."""
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        def work(conn: sqlite3.Connection) -> None:
            marks = ", ".join("?" for _ in ids)
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE id IN ({marks}) AND status = 'pending' "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids],
            )
            conn.execute(
                f"UPDATE wake_requests SET status = 'void', status_reason = ? WHERE id IN ({marks}) "
                "AND status = 'pending'",
                [reason, *ids],
            )

        await self.run(work)

    async def wakes_drop(self, wake_ids: Iterable[int], reason: str) -> None:
        """Drop wake requests that wait or are on their way, and the messages they were to hand over, with the reason.

        Like ``wakes_void``, and also for one that is on record as handed
        over and not as taken: what it was to bring cannot be said (it is
        gone from the record), so it is neither left as handed over nor
        handed over again.
        """
        ids = [int(item) for item in wake_ids]
        if not ids:
            return

        def work(conn: sqlite3.Connection) -> None:
            marks = ", ".join("?" for _ in ids)
            open_ones = f"id IN ({marks}) AND (status = 'pending' OR (status = 'fired' AND taken_at IS NULL))"
            conn.execute(
                "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
                "WHERE status IN ('queued', 'delivered') AND id IN "
                f"(SELECT message_id FROM wake_requests WHERE {open_ones} "
                "AND reason = 'message' AND message_id IS NOT NULL)",
                [reason, *ids],
            )
            conn.execute(
                f"UPDATE wake_requests SET status = 'void', status_reason = ? WHERE {open_ones}", [reason, *ids]
            )

        await self.run(work)

    def _void_all(self, conn: sqlite3.Connection, reason: str, upto: int | None) -> int:
        """Drop the notes that wait, and those that are on their way; returns how many requests went with them."""
        # Which notes, where only those up to one are dropped, is told by
        # what hands them over: a note and that are written together, and
        # that is what is numbered in the order of writing (``notes_mark``).
        until = " AND id <= ?" if upto is not None else ""
        extra = [self._upto(upto)] if upto is not None else []
        theirs = "commission_id IS NULL AND reason = 'message' AND message_id IS NOT NULL"
        among = f" AND id IN (SELECT message_id FROM wake_requests WHERE {theirs}{until})" if upto is not None else ""
        conn.execute(
            f"UPDATE messages SET status = 'void', status_reason = ? WHERE status = 'queued' AND kind = 'note'{among}",
            [reason, *extra],
        )
        # On record as handed to a commission and not as taken by its
        # session: put back later, it would be pending behind the stop's
        # back, and a process that ends before that would leave it to be
        # handed over by the next. Dropped here, where the stop is written.
        on_its_way = "status = 'fired' AND taken_at IS NULL AND commission_id IS NULL AND reason = 'message'"
        conn.execute(
            "UPDATE messages SET status = 'void', status_reason = ?, delivered_at = NULL, delivered_to = NULL "
            "WHERE status = 'delivered' AND kind = 'note' AND id IN "
            f"(SELECT message_id FROM wake_requests WHERE {on_its_way} AND message_id IS NOT NULL{until})",
            [reason, *extra],
        )
        cursor = conn.execute(
            "UPDATE wake_requests SET status = 'void', status_reason = ? "
            f"WHERE commission_id IS NULL AND (status = 'pending' OR ({on_its_way})){until}",
            [reason, *extra],
        )
        return int(cursor.rowcount or 0)

    async def wakes_void_all(self, reason: str, *, upto: int | None = None) -> int:
        """Drop every note that waits to be handed over, and what would hand it over; returns how many.

        For a stop of everything. What is dropped here is what no
        commission asked for: the notes sessions wrote to one another,
        which would have a commission filed, or one taken up, after the
        stop. Those that wait, and those that are on record as handed to
        a commission whose session has not taken them: the stop ends that
        commission, and the note would be put back afterwards. What a
        commission asked for itself (a time it set, word of a note it
        sent) is dropped with that commission, in the transaction that
        ends it (``_transition``): the stop ends every commission under
        way, a resting one included, and one it could not end keeps what
        would wake it.

        With ``upto`` (what ``notes_mark`` said when the stop came), only
        the notes written by then: a stop is not to take what is written
        after it, also where its dropping is made up for later (the
        ledger could not be written when it came).
        """
        return await self.run(lambda conn: self._void_all(conn, reason, upto))

    async def waiting_view(self, commission_id: str) -> tuple[Commission | None, list[WakeRequest], int]:
        """Return a commission, what it asked to be woken for, and how many notes wait for its session, read together.

        For telling of it in one line: whether it rests and what would
        wake it are read in one look, so that the line does not say of a
        commission that was just woken that it rests until the next of
        its times.
        """

        def work(conn: sqlite3.Connection) -> tuple[Commission | None, list[WakeRequest], int]:
            commission = _commission(
                conn.execute("SELECT * FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            )
            if commission is None:
                return None, [], 0
            own = conn.execute(
                "SELECT * FROM wake_requests WHERE commission_id = ? AND status = 'pending' ORDER BY due_at, id",
                (commission_id,),
            ).fetchall()
            notes = 0
            if commission.session_id:
                notes = int(
                    conn.execute(
                        "SELECT COUNT(*) AS n FROM wake_requests WHERE session_id = ? AND status = 'pending' "
                        "AND commission_id IS NULL AND reason = 'message'",
                        (commission.session_id,),
                    ).fetchone()["n"]
                )
            return commission, [item for item in (_wake(row) for row in own) if item], notes

        return await self.run(work)

    async def forks_of(self, session_id: str) -> list[Session]:
        """Return the sessions that were made from a session by copying what was said in it, the oldest first."""

        def work(conn: sqlite3.Connection) -> list[Session]:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE forked_from = ? ORDER BY created_at, rowid", (session_id,)
            ).fetchall()
            return [item for item in (_session(row) for row in rows) if item]

        return await self.run(work)

    async def begin_compacting(self, session_id: str) -> bool:
        """Write a closed session as being summed up by the host; False for one that is not closed.

        Looked at and written together: a session a commission has got to
        work in since, or one that holds nothing any more, stays as it is.
        """

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                "UPDATE sessions SET status = 'compacting' WHERE id = ? AND status = 'closed'", (session_id,)
            )
            return cursor.rowcount > 0

        return await self.run(work)

    async def end_compacting(self, session_id: str, *, compacted: bool) -> None:
        """Write a session the host had summed up as closed again, and when it was summed up if it was.

        Only one that still stands as being summed up: a commission that
        got to work in it meanwhile has written where it stands, and that
        is not written over.

        A summary made leaves how long the conversation is unknown until
        the next request says (``context_tokens`` goes back to 0): what
        stood there was the length it was summed up from, and a commission
        that ends in the session without a model request (it failed before
        its first) would have it summed up a second time.
        """

        def work(conn: sqlite3.Connection) -> None:
            conn.execute("UPDATE sessions SET status = 'closed' WHERE id = ? AND status = 'compacting'", (session_id,))
            if compacted:
                conn.execute(
                    "UPDATE sessions SET compacted_at = ?, context_tokens = 0 WHERE id = ?", (self._clock(), session_id)
                )

        await self.run(work)

    # -- usage ------------------------------------------------------------

    @staticmethod
    def _root(conn: sqlite3.Connection, commission_id: str) -> sqlite3.Row | None:
        """Return the commission no task agent started that a commission descends from (itself, if it is one)."""
        seen: set[str] = set()
        current: str | None = commission_id
        row = None
        while current and current not in seen:
            seen.add(current)
            found = conn.execute("SELECT * FROM commissions WHERE id = ?", (current,)).fetchone()
            if found is None:
                break
            row = found
            current = found["parent_id"]
        return row

    async def add_usage(
        self,
        *,
        session_id: str | None = None,
        commission_id: str | None = None,
        requests: int = 1,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cache_read: int = 0,
        cache_write: int = 0,
        context_tokens: int | None = None,
    ) -> None:
        """Add what model requests used to a session and to the commission they were made for.

        With the session (``session_id``), and with the commission
        (``commission_id``) and every commission it descends from: what a
        task agent started by another uses is that one's as well, up to
        the commission no task agent started. Either may be left out: a
        request made for no commission (the host summing up a session
        nothing is at work in) is the session's alone. ``context_tokens``,
        when given, is how long the session's conversation was as of the
        request. Nothing else of a commission changes, and nobody is told.
        """
        # The columns that are counted, and no other: in the order of ``_USAGE_COLUMNS``.
        amounts = (requests, tokens_in, tokens_out, cache_read, cache_write)
        added = {name: max(0, int(amount)) for name, amount in zip(_USAGE_COLUMNS, amounts, strict=True)}
        assignments = ", ".join(f"{name} = {name} + ?" for name in added)

        def work(conn: sqlite3.Connection) -> None:
            if session_id:
                conn.execute(f"UPDATE sessions SET {assignments} WHERE id = ?", [*added.values(), session_id])
                if context_tokens is not None and context_tokens > 0:
                    conn.execute(
                        "UPDATE sessions SET context_tokens = ? WHERE id = ?", (int(context_tokens), session_id)
                    )
            seen: set[str] = set()
            current = commission_id
            while current and current not in seen:
                seen.add(current)
                conn.execute(f"UPDATE commissions SET {assignments} WHERE id = ?", [*added.values(), current])
                row = conn.execute("SELECT parent_id FROM commissions WHERE id = ?", (current,)).fetchone()
                current = row["parent_id"] if row is not None else None

        await self.run(work)

    async def usage_standing(self, commission_id: str) -> UsageStanding | None:
        """Return how much the work a commission belongs to has used and how much it may; None for an unknown one."""

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            row = conn.execute("SELECT wind_up_left FROM commissions WHERE id = ?", (commission_id,)).fetchone()
            root = _commission(self._root(conn, commission_id))
            if row is None or root is None:
                return None
            return UsageStanding(
                root.id,
                root.tokens,
                root.usage_allowed,
                bool(root.usage_refused),
                row["wind_up_left"],
            )

        return await self.run(work)

    async def allow_usage(self, commission_id: str, tokens: int) -> UsageStanding | None:
        """Let the work a commission belongs to use ``tokens`` more than it has used by now.

        Written with the commission no task agent started, from what it
        has used when this is written: what was used while the user was
        being asked is not taken from what they allowed. Also clears any
        current-round refusal on the root and wind-up countdowns on its
        commission tree.
        """

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            root = _commission(self._root(conn, commission_id))
            if root is None:
                return None
            allowed = root.tokens + max(0, int(tokens))
            conn.execute(
                "UPDATE commissions SET usage_allowed = ?, usage_refused = 0 WHERE id = ?",
                (allowed, root.id),
            )
            conn.execute(
                "WITH RECURSIVE tree(id) AS ("
                "SELECT ? UNION ALL "
                "SELECT c.id FROM commissions c JOIN tree t ON c.parent_id = t.id"
                ") UPDATE commissions SET wind_up_left = NULL WHERE id IN (SELECT id FROM tree)",
                (root.id,),
            )
            self._event(conn, root.id, "usage_allowed", {"used": root.tokens, "allowed": allowed})
            return UsageStanding(root.id, root.tokens, allowed, False, None)

        return await self.run(work)

    async def note_usage_refusal(
        self, commission_id: str, *, wind_up_left: int | None = None
    ) -> UsageStanding | None:
        """Persist current-round usage refusal on the root and optional remaining wind-up steps on ``commission_id``.

        State table for per-round usage refusal and wind-up (columns ``usage_refused``
        and ``wind_up_left`` on ``commissions``):

        - U0 working (refused=0, wind_up=NULL) --user denies--> refused=1 on root,
          wind_up=max(0, R-1) on commission (skipped if already in ENDED_STATUSES)
        - U1 working (wind_up=N > 0) --budget step--> wind_up=N-1 (``set_usage_wind_up``)
        - U2 working (wind_up=0) --budget step--> status='blocked' -> U5 clears both
        - U3 working (resting) -> queued -> working: both columns preserved across rest
          and host restart (``_reconcile`` leaves resting commissions untouched)
        - U4 allow_usage: raises ``usage_allowed``, clears ``usage_refused=0`` on root
          and ``wind_up_left=NULL`` across its commission tree
        - U5/U6 entering or leaving ``ENDED_STATUSES`` in ``_transition``: clears
          ``wind_up_left=NULL`` on commission and ``usage_refused=0`` when root
        """

        def work(conn: sqlite3.Connection) -> UsageStanding | None:
            row = conn.execute(
                "SELECT id, status, wind_up_left FROM commissions WHERE id = ?",
                (commission_id,),
            ).fetchone()
            root = _commission(self._root(conn, commission_id))
            if row is None or root is None:
                return None
            refused = bool(root.usage_refused)
            if root.status not in ENDED_STATUSES:
                conn.execute("UPDATE commissions SET usage_refused = 1 WHERE id = ?", (root.id,))
                refused = True
            stored_left = row["wind_up_left"]
            if wind_up_left is not None and row["status"] not in ENDED_STATUSES:
                stored_left = max(0, int(wind_up_left))
                conn.execute(
                    "UPDATE commissions SET wind_up_left = ? WHERE id = ?",
                    (stored_left, commission_id),
                )
            return UsageStanding(root.id, root.tokens, root.usage_allowed, refused, stored_left)

        return await self.run(work)

    async def set_usage_wind_up(self, commission_id: str, wind_up_left: int) -> bool:
        """Persist the remaining wrap-up request count for a live (non-ended) commission."""
        ended = tuple(sorted(ENDED_STATUSES))
        marks = ", ".join("?" for _ in ended)
        remaining = max(0, int(wind_up_left))

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                f"UPDATE commissions SET wind_up_left = ? WHERE id = ? AND status NOT IN ({marks})",
                (remaining, commission_id, *ended),
            )
            return cursor.rowcount > 0

        return await self.run(work)

    # -- events -----------------------------------------------------------

    def _event(self, conn: sqlite3.Connection, commission_id: str, kind: str, payload: dict[str, Any]) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM events WHERE commission_id = ?", (commission_id,)
        ).fetchone()
        seq = int(row["next"])
        conn.execute(
            "INSERT INTO events (commission_id, seq, ts, type, payload) VALUES (?, ?, ?, ?, ?)",
            (commission_id, seq, self._clock(), kind, _dump(payload)),
        )
        return seq

    async def append_event(self, commission_id: str, kind: str, payload: dict[str, Any] | None = None) -> int:
        """Append one event to a commission and return its sequence number."""
        return await self.run(lambda conn: self._event(conn, commission_id, kind, payload or {}))

    async def append_events(self, commission_id: str, items: list[tuple[str, dict[str, Any]]]) -> None:
        """Append several events in one transaction."""
        if not items:
            return

        def work(conn: sqlite3.Connection) -> None:
            for kind, payload in items:
                self._event(conn, commission_id, kind, payload)

        await self.run(work)

    async def ended_lately(self, lanlan_name: str, *, since: float, limit: int) -> list[Commission]:
        """Return her commissions a task agent worked on in a session that ended since ``since``, the last to end first.

        Done, failed or stopped; her own (not one a task agent started for
        itself). Chosen and ordered here, before the limit: taken from the
        newest by when they were filed, one that was long at work and has
        just ended would be left out behind those filed after it.
        """
        statuses = sorted(ENDED_STATUSES - {"blocked"})

        def work(conn: sqlite3.Connection) -> list[Commission]:
            rows = conn.execute(
                "SELECT * FROM commissions WHERE lanlan_name = ? AND route = 'task_agent' "
                "AND parent_id IS NULL AND session_id IS NOT NULL "
                f"AND status IN ({', '.join('?' for _ in statuses)}) AND updated_at >= ? "
                "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (lanlan_name, *statuses, since, int(limit)),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item]

        return await self.run(work)

    async def opened_last(self, session_id: str) -> str | None:
        """Return the commission whose opening message a session took last; None when it took none.

        A session is at one commission at a time, and which one is told by
        the opening message it took last. A commission that got stuck lets
        its session go on with the next; taken up again after that, it is
        no longer the one its session is at.

        Only what this session took counts: a commission that was begun in
        a copy of it and handed back (``TaskAgentManager``) took its
        opening message there, which this session never saw. An ``opened``
        event names the session it was taken in.
        """

        def work(conn: sqlite3.Connection) -> str | None:
            # Among the commissions of this session and of the session it was
            # copied from, if it is a copy: one that took its opening message
            # in a copy and was handed back is the other one's by now.
            row = conn.execute(
                "SELECT events.commission_id FROM events "
                "JOIN commissions ON commissions.id = events.commission_id "
                "WHERE (commissions.session_id IN (?, (SELECT forked_from FROM sessions WHERE id = ?)) "
                # One a leader took and handed over is its member's by now.
                "OR commissions.handed_by = ?) "
                f"AND events.type = 'opened' AND {_OPENED_IN} = ? "
                "ORDER BY events.rowid DESC LIMIT 1",
                (session_id, session_id, session_id, session_id),
            ).fetchone()
            return str(row["commission_id"]) if row is not None else None

        return await self.run(work)

    async def opened_in(self, commission_id: str, session_id: str) -> float | None:
        """Return when a session first took the opening message of a commission; None when it never did.

        Like ``first_event_at(commission_id, "opened")``, for one session:
        a commission begun in a copy of a session and handed back to the
        session itself is opened anew there.
        """

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT events.ts FROM events JOIN commissions ON commissions.id = events.commission_id "
                f"WHERE events.commission_id = ? AND events.type = 'opened' AND {_OPENED_IN} = ? "
                "ORDER BY events.seq LIMIT 1",
                (commission_id, session_id),
            ).fetchone()
            return row["ts"] if row is not None else None

        return await self.run(work)

    async def filed_order(self, commission_ids: list[str]) -> dict[str, int]:
        """Return, for each of these commissions on record, a number that says in which order they were filed.

        The order the ledger took them in (its row numbers): no two share
        one, also where they were filed within the same tick of the clock.
        """
        ids = list(dict.fromkeys(commission_ids))
        if not ids:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, int]:
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(f"SELECT id, rowid AS filed FROM commissions WHERE id IN ({marks})", ids).fetchall()
            return {str(row["id"]): int(row["filed"]) for row in rows}

        return await self.run(work)

    async def carried_on_in(self, session_id: str) -> bool:
        """Return whether a session is a copy the host made to carry a commission on in (``TaskAgentManager``).

        Told by the ``carried_on_in_copy`` event of the commission it was
        made for, which names the copy: that commission may be the session
        itself's by now (handed back), and a later one that follows it up
        in the copy has no such event of its own.
        """

        def work(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                f"SELECT 1 FROM sessions WHERE id = ? AND {_CARRIED_IN.format(copy='sessions.id', source='sessions.forked_from')}",
                (session_id,),
            ).fetchone()
            return row is not None

        return await self.run(work)

    async def forked_work(self, session_id: str, *, limit: int) -> list[Commission]:
        """Return the commissions copies of a session finished that the session was not told of yet, the most recent first.

        Those a commission of the session's project was carried on in
        (``TaskAgentManager``): no task agent's, which leaves out the
        copies that answered a question (filed under the commission that
        asked) as well. Done, stuck or failed, with what came of them. One the
        session was told of has a ``told_to_session`` event (written once
        the session took the message that told it).
        """

        def work(conn: sqlite3.Connection) -> list[Commission]:
            rows = conn.execute(
                "SELECT commissions.* FROM commissions JOIN sessions ON sessions.id = commissions.session_id "
                "WHERE sessions.forked_from = ? AND sessions.kind = 'fork' AND commissions.parent_id IS NULL "
                "AND commissions.status IN ('done', 'blocked', 'failed') "
                # In a copy made to carry a commission on in, not one made
                # by other means.
                f"AND {_CARRIED_IN.format(copy='sessions.id', source='sessions.forked_from')} "
                "AND NOT EXISTS (SELECT 1 FROM events WHERE events.commission_id = commissions.id "
                "AND events.type = 'told_to_session') "
                "ORDER BY commissions.updated_at DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            return [item for item in (_commission(row) for row in rows) if item is not None]

        return await self.run(work)

    async def first_event_at(self, commission_id: str, kind: str) -> float | None:
        """Time when this commission first recorded an event of the requested kind."""
        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT ts FROM events WHERE commission_id = ? AND type = ? ORDER BY seq LIMIT 1",
                (commission_id, kind),
            ).fetchone()
            return row["ts"] if row is not None else None

        return await self.run(work)

    async def has_event(self, commission_id: str, kind: str) -> bool:
        """Return whether a commission has an event of a kind."""
        return await self.first_event_at(commission_id, kind) is not None

    async def last_event_in(
        self, session_id: str, kind: str, *, text_field: str | None = None,
        matching: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Return the latest event of a kind in a session with the requested payload fields."""

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            query = (
                "SELECT events.payload FROM events JOIN commissions ON commissions.id = events.commission_id "
                "WHERE commissions.session_id = ? AND events.type = ?"
            )
            args = (session_id, kind)
            if text_field is not None:
                query += " AND json_type(events.payload, ?) = 'text'"
                args += (f"$.{text_field}",)
            for name, value in (matching or {}).items():
                query += " AND json_extract(events.payload, ?) = ?"
                args += (f"$.{name}", value)
            row = conn.execute(query + " ORDER BY events.rowid DESC LIMIT 1", args).fetchone()
            return _load(row["payload"]) if row is not None else None

        return await self.run(work)

    async def events(self, commission_id: str, *, after: int = 0, limit: int = 500) -> list[LedgerEvent]:
        def work(conn: sqlite3.Connection) -> list[LedgerEvent]:
            rows = conn.execute(
                "SELECT * FROM events WHERE commission_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (commission_id, after, limit),
            ).fetchall()
            return [
                LedgerEvent(row["commission_id"], row["seq"], row["ts"], row["type"], _load(row["payload"]))
                for row in rows
            ]

        return await self.run(work)

    @staticmethod
    def _events_have_external_success(rows: list[sqlite3.Row]) -> bool:
        pending_by_cid: dict[str, dict[str, tuple[str, str]]] = {}
        for row in rows:
            cid = str(row["commission_id"] or "")
            kind = str(row["type"] or "")
            payload = _load(row["payload"])
            if not isinstance(payload, dict):
                continue
            if kind == "tool_start":
                tool_name = str(payload.get("tool_name") or "")
                saved_target = payload.get("capability_target")
                if isinstance(saved_target, str) and saved_target.strip():
                    target_name = saved_target.strip()
                else:
                    target_name = extract_capability_target(payload.get("args"))
                if is_external_taint_tool(tool_name, target_name):
                    call_id = str(payload.get("tool_call_id") or "")
                    pending_by_cid.setdefault(cid, {})[call_id] = (tool_name, target_name)
            elif kind == "tool_end":
                pending = pending_by_cid.get(cid)
                if not pending:
                    continue
                call_id = str(payload.get("tool_call_id") or "")
                matched = pending.pop(call_id, None)
                if matched is None and not call_id:
                    tool_name = str(payload.get("tool_name") or "")
                    for key_id, pair in list(pending.items()):
                        if pair[0] == tool_name:
                            matched = pending.pop(key_id)
                            break
                if matched is not None and not payload.get("is_error"):
                    return True
        return False

    _EXECUTION_EVENT_TYPES: tuple[str, ...] = (
        "opened",
        "usage",
        "text",
        "thinking",
        "tool_start",
        "tool_end",
        "tool_update",
        "turn_end",
        "report",
        "ended",
        "compacted",
        "progress",
        "steered",
        "taken",
        "tool_answered",
        "answered",
        "told",
        "lesson",
        "feedback",
        "subagent_started",
        "capability_denied",
        "runtime_fallback",
        "resumed",
    )

    @classmethod
    def _session_is_tainted_conn(
        cls,
        conn: sqlite3.Connection,
        session_id: str,
        *,
        seen_sids: set[str] | None = None,
        max_event_ts: float | None = None,
        max_event_rowid: int | None = None,
    ) -> bool:
        """Return whether ``session_id`` (or its pre-fork origin) is tainted in its current transcript generation."""
        cached_unbounded = seen_sids if seen_sids is not None else set()
        walk_seen: set[str] = set()
        cur_sid: str | None = session_id
        ts_bound = max_event_ts
        rowid_bound = max_event_rowid
        for _ in range(16):
            if not cur_sid or cur_sid in walk_seen:
                break
            unbounded = rowid_bound is None and ts_bound is None
            if unbounded and cur_sid in cached_unbounded:
                break
            walk_seen.add(cur_sid)
            if unbounded:
                cached_unbounded.add(cur_sid)
            srow = conn.execute(
                "SELECT status, space_tainted, forked_from, forked_event_rowid, created_at FROM sessions WHERE id = ?",
                (cur_sid,),
            ).fetchone()
            if srow is None:
                break
            if unbounded and srow["status"] == "cleared":
                return False
            if unbounded and srow["space_tainted"]:
                return True
            clean_clauses = ["c.session_id = ?", "e.type = 'session_cleaned'"]
            clean_params: list[Any] = [cur_sid]
            if rowid_bound is not None:
                clean_clauses.append("e.rowid <= ?")
                clean_params.append(rowid_bound)
            if ts_bound is not None:
                clean_clauses.append("e.ts <= ?")
                clean_params.append(ts_bound)
            clean_rows = conn.execute(
                "SELECT e.rowid, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                f"WHERE {' AND '.join(clean_clauses)} "
                "ORDER BY e.rowid DESC",
                clean_params,
            ).fetchall()
            last_clean_rowid: int | None = None
            for clean_row in clean_rows:
                payload = _load(clean_row["payload"])
                target_sid = payload.get("session_id") if isinstance(payload, dict) else None
                if target_sid in (None, cur_sid):
                    last_clean_rowid = int(clean_row["rowid"])
                    break
            clauses = ["c.session_id = ?", "e.type IN ('tool_start', 'tool_end')"]
            params: list[Any] = [cur_sid]
            if last_clean_rowid is not None:
                clauses.append("e.rowid > ?")
                params.append(last_clean_rowid)
            if rowid_bound is not None:
                clauses.append("e.rowid <= ?")
                params.append(rowid_bound)
            if ts_bound is not None:
                clauses.append("e.ts <= ?")
                params.append(ts_bound)
            ev_rows = conn.execute(
                "SELECT e.commission_id, e.type, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY e.commission_id, e.seq",
                params,
            ).fetchall()
            if cls._events_have_external_success(ev_rows):
                return True
            if last_clean_rowid is not None:
                # Session transcript was cleared after creation; pre-fork history is gone.
                break
            parent_sid = srow["forked_from"]
            if not parent_sid:
                break
            if srow["forked_event_rowid"] is not None:
                fork_rowid = int(srow["forked_event_rowid"])
                rowid_bound = fork_rowid if rowid_bound is None else min(rowid_bound, fork_rowid)
            else:
                created_at = srow["created_at"]
                if created_at is not None:
                    ts_bound = float(created_at) if ts_bound is None else min(ts_bound, float(created_at))
            cur_sid = str(parent_sid)
        return False

    async def commission_is_space_tainted(
        self,
        commission_id: str,
        *,
        include_descendants: bool = False,
        extra_commission_ids: Iterable[str] = (),
    ) -> bool:
        """Return whether a commission, its active session, its parent lineage, or (optionally) descendants ingested external untrusted content.

        Checks persisted ``sessions.space_tainted`` flags first and falls back to
        scanning persisted ``tool_start``/``tool_end`` events after the latest
        ``session_cleaned`` boundary for non-cleared sessions so a failed taint
        write before restart still fails closed without re-tainting cleared sessions.
        """

        def _check_commission_row(
            conn: sqlite3.Connection, cid: str, crow: sqlite3.Row, seen_sids: set[str]
        ) -> bool:
            if str(crow["origin_trust_tier"] or "T0") == "T2":
                return True
            # Always check this commission's own recorded tool calls unconditionally so a
            # delayed review of an old pre-clear commission cannot gain clean trust after
            # its session is later cleared and reused.
            own_ev = conn.execute(
                "SELECT commission_id, type, payload FROM events "
                "WHERE commission_id = ? AND type IN ('tool_start', 'tool_end') ORDER BY seq",
                (cid,),
            ).fetchall()
            if self._events_have_external_success(own_ev):
                return True
            # Check any fork copy sessions this commission worked in before handing back
            # to its source session so taint recorded on the fork is never missed after hand-back.
            copy_rows = conn.execute(
                "SELECT type, payload FROM events WHERE commission_id = ? "
                "AND type IN ('carried_on_in_copy', 'handed_back', 'back_from_copy')",
                (cid,),
            ).fetchall()
            cur_sid_str = str(crow["session_id"] or "")
            for copy_row in copy_rows:
                cp = _load(copy_row["payload"])
                if not isinstance(cp, dict):
                    continue
                copy_sid = cp.get("session_id") if copy_row["type"] == "carried_on_in_copy" else cp.get("copy")
                if copy_sid and str(copy_sid) != cur_sid_str:
                    if self._session_is_tainted_conn(conn, str(copy_sid), seen_sids=seen_sids):
                        return True
            sid = crow["session_id"]
            if not sid:
                return False
            sid_str = str(sid)
            cid_clean_rows = conn.execute(
                "SELECT rowid, payload FROM events "
                "WHERE commission_id = ? AND type = 'session_cleaned' ORDER BY rowid ASC",
                (cid,),
            ).fetchall()
            cid_cleans = [
                int(r["rowid"])
                for r in cid_clean_rows
                if not isinstance(p := _load(r["payload"]), dict) or p.get("session_id") in (None, sid_str)
            ]
            if not cid_cleans:
                # Current (post-latest-clear) generation of this session.
                return self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids)
            # Pre-clear commission: partition this session's transcript history into
            # clear-bounded generations and inspect every generation this commission
            # was created in or actually executed in (including resumed intermediate
            # generations), checking both persisted generation taint flags and events.
            all_clean_rows = conn.execute(
                "SELECT e.commission_id, e.rowid, e.payload FROM events e "
                "JOIN commissions c ON c.id = e.commission_id "
                "WHERE c.session_id = ? AND e.type = 'session_cleaned' "
                "ORDER BY e.rowid ASC",
                (sid_str,),
            ).fetchall()
            cleans_by_cid: dict[str, list[tuple[int, bool]]] = {}
            for r in all_clean_rows:
                p = _load(r["payload"])
                if isinstance(p, dict) and p.get("session_id") not in (None, sid_str):
                    continue
                was_tainted = bool(isinstance(p, dict) and p.get("space_tainted"))
                cleans_by_cid.setdefault(str(r["commission_id"]), []).append((int(r["rowid"]), was_tainted))
            total_cleans = max((len(lst) for lst in cleans_by_cid.values()), default=0)
            if total_cleans == 0:
                return self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids)
            batches: list[tuple[int, int, bool]] = []
            for clear_idx in range(1, total_cleans + 1):
                from_end = total_cleans - clear_idx + 1
                entries = [lst[-from_end] for lst in cleans_by_cid.values() if len(lst) >= from_end]
                if not entries:
                    continue
                batches.append(
                    (
                        min(r for r, _ in entries),
                        max(r for r, _ in entries),
                        any(t for _, t in entries),
                    )
                )
            num_batches = len(batches)
            k = len(cid_cleans)
            active_gens: set[int] = {max(0, num_batches - k)}
            exec_types = (*self._EXECUTION_EVENT_TYPES, "status")
            exec_placeholders = ", ".join("?" for _ in exec_types)
            ev_rows = conn.execute(
                f"SELECT rowid, type, payload FROM events WHERE commission_id = ? "
                f"AND type IN ({exec_placeholders})",
                (cid, *exec_types),
            ).fetchall()
            ev_rowids: list[int] = []
            for erow in ev_rows:
                ev_type = erow["type"]
                if ev_type == "status":
                    sp = _load(erow["payload"])
                    if not isinstance(sp, dict):
                        continue
                    dest = sp.get("to") or sp.get("status")
                    src = sp.get("from")
                    if dest == "waiting_user" and src == "queued":
                        continue
                    if dest not in ("working", "waiting_user", "done", "blocked") and not (
                        dest in ("failed", "stopped") and src == "working"
                    ):
                        continue
                elif ev_type == "told":
                    sp = _load(erow["payload"])
                    if isinstance(sp, dict) and sp.get("queued") is True:
                        continue
                ev_rowids.append(int(erow["rowid"]))
            for er in ev_rowids:
                placed = False
                for g_idx, (b_min, _b_max, _b_taint) in enumerate(batches):
                    if er < b_min:
                        active_gens.add(g_idx)
                        placed = True
                        break
                if not placed:
                    active_gens.add(num_batches)
            for g_idx in sorted(active_gens):
                if g_idx >= num_batches:
                    if self._session_is_tainted_conn(conn, sid_str, seen_sids=seen_sids):
                        return True
                    continue
                upper_rowid, _b_max, batch_tainted = batches[g_idx]
                if batch_tainted:
                    return True
                lower_rowid = batches[g_idx - 1][1] if g_idx > 0 else None
                clauses = ["c.session_id = ?", "e.type IN ('tool_start', 'tool_end')", "e.rowid < ?"]
                params: list[Any] = [sid_str, upper_rowid]
                if lower_rowid is not None:
                    clauses.append("e.rowid > ?")
                    params.append(lower_rowid)
                hist_ev = conn.execute(
                    "SELECT e.commission_id, e.type, e.payload FROM events e "
                    "JOIN commissions c ON c.id = e.commission_id "
                    f"WHERE {' AND '.join(clauses)} "
                    "ORDER BY e.commission_id, e.seq",
                    params,
                ).fetchall()
                if self._events_have_external_success(hist_ev):
                    return True
                if g_idx == 0:
                    # Generation 0 (before the session's first clear): check pre-fork lineage too.
                    srow = conn.execute(
                        "SELECT forked_from, forked_event_rowid, created_at FROM sessions WHERE id = ?",
                        (sid_str,),
                    ).fetchone()
                    if srow is not None and srow["forked_from"]:
                        fork_rowid = int(srow["forked_event_rowid"]) if srow["forked_event_rowid"] is not None else None
                        fork_ts = float(srow["created_at"]) if fork_rowid is None and srow["created_at"] is not None else None
                        if self._session_is_tainted_conn(
                            conn,
                            str(srow["forked_from"]),
                            seen_sids=set(),
                            max_event_ts=fork_ts,
                            max_event_rowid=fork_rowid,
                        ):
                            return True
            return False

        extra_ids = tuple(dict.fromkeys(str(item) for item in extra_commission_ids if item))

        def work(conn: sqlite3.Connection) -> bool:
            seen_cids: set[str] = set()
            seen_sids: set[str] = set()
            cur_cid: str | None = commission_id
            for _ in range(16):
                if not cur_cid or cur_cid in seen_cids:
                    break
                seen_cids.add(cur_cid)
                crow = conn.execute(
                    "SELECT session_id, parent_id, origin_trust_tier FROM commissions WHERE id = ?",
                    (cur_cid,),
                ).fetchone()
                if crow is None:
                    break
                if _check_commission_row(conn, cur_cid, crow, seen_sids):
                    return True
                cur_cid = crow["parent_id"]
            if include_descendants or extra_ids:
                queue: list[str] = [commission_id] if include_descendants else []
                desc_seen: set[str] = set(seen_cids)
                desc_seen.add(commission_id)
                for extra_cid in extra_ids:
                    if extra_cid in desc_seen:
                        continue
                    desc_seen.add(extra_cid)
                    erow = conn.execute(
                        "SELECT id, session_id, parent_id, origin_trust_tier FROM commissions WHERE id = ?",
                        (extra_cid,),
                    ).fetchone()
                    if erow is not None and _check_commission_row(conn, extra_cid, erow, seen_sids):
                        return True
                    if include_descendants:
                        queue.append(extra_cid)
                visited_desc = 0
                truncated_desc = False
                while include_descendants and queue and visited_desc < 256:
                    parent = queue.pop(0)
                    remaining = 256 - visited_desc
                    child_rows = conn.execute(
                        "SELECT id, session_id, parent_id, origin_trust_tier FROM commissions "
                        "WHERE parent_id = ? ORDER BY created_at, rowid LIMIT ?",
                        (parent, remaining + 1),
                    ).fetchall()
                    if len(child_rows) > remaining:
                        truncated_desc = True
                        child_rows = child_rows[:remaining]
                    for child in child_rows:
                        if visited_desc >= 256:
                            truncated_desc = True
                            break
                        cid = str(child["id"])
                        if cid in desc_seen:
                            continue
                        desc_seen.add(cid)
                        visited_desc += 1
                        if _check_commission_row(conn, cid, child, seen_sids):
                            return True
                        queue.append(cid)
                if include_descendants and truncated_desc:
                    # Fail closed whenever a descendant fetch was truncated by the
                    # 256-node budget, even if pre-checked extra_commission_ids
                    # kept visited_desc below 256.
                    return True
                if include_descendants and visited_desc >= 256:
                    for pending_parent in queue:
                        for extra in conn.execute(
                            "SELECT id FROM commissions WHERE parent_id = ?",
                            (pending_parent,),
                        ):
                            if str(extra["id"]) not in desc_seen:
                                return True
            return False

        return await self.run(work)

    # -- what happened between sessions, for a screen ------------------------

    async def timeline(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        after: str | None = None,
        limit: int,
    ) -> dict[str, Any]:
        """Return a page of what happened, in order; ``timeline.read_timeline``. Reads only.

        Texts are as recorded: shortening them here would hold the ledger's
        one thread, and every write waiting on it, for each of them. Like
        any first use, the first call opens the ledger, which puts right what
        an earlier host process left (``_reconcile``); a cursor that is not
        one is refused before that.
        """
        parse_cursor(after)
        return await self.run(
            lambda conn: read_timeline(conn, project=project, lanlan_name=lanlan_name, after=after, limit=limit)
        )

    async def timeline_before(self, after: str, *, limit: int, count_most: int) -> dict[str, Any]:
        """Return how many entries of the timeline come before a cursor and how the sessions stood there; ``timeline.read_before``."""
        parse_cursor(after)
        return await self.run(lambda conn: read_before(conn, after=after, limit=limit, count_most=count_most))

    async def waits(
        self,
        *,
        project: str | None = None,
        lanlan_name: str | None = None,
        limit: int,
    ) -> dict[str, Any]:
        """Return who waits for whom now; ``timeline.read_waits``. Reads only; texts as recorded."""
        return await self.run(lambda conn: read_waits(conn, project=project, lanlan_name=lanlan_name, limit=limit))

    # -- outbox -----------------------------------------------------------

    def _outbox_insert(
        self, conn: sqlite3.Connection, commission_id: str | None, kind: str, payload: dict[str, Any]
    ) -> int:
        now = self._clock()
        cursor = conn.execute(
            "INSERT INTO outbox (commission_id, kind, payload, created_at, next_attempt_at) VALUES (?, ?, ?, ?, ?)",
            (commission_id, kind, _dump(payload), now, now),
        )
        return int(cursor.lastrowid or 0)

    async def outbox_add(self, commission_id: str | None, kind: str, payload: dict[str, Any]) -> int:
        """Store a report for the main server; it is sent afterwards."""
        return await self.run(lambda conn: self._outbox_insert(conn, commission_id, kind, payload))

    @staticmethod
    def _outbox_item(row: sqlite3.Row) -> OutboxItem:
        return OutboxItem(
            id=row["id"],
            commission_id=row["commission_id"],
            kind=row["kind"],
            payload=_load(row["payload"]),
            created_at=row["created_at"],
            attempts=row["attempts"],
            next_attempt_at=row["next_attempt_at"],
            sent_at=row["sent_at"],
            last_error=row["last_error"],
        )

    async def outbox_pending(self, *, due_by: float | None = None, limit: int = 50) -> list[OutboxItem]:
        """Return unsent reports, oldest first; with ``due_by`` only those due by then."""

        def work(conn: sqlite3.Connection) -> list[OutboxItem]:
            sql = "SELECT * FROM outbox WHERE sent_at IS NULL"
            params: list[Any] = []
            if due_by is not None:
                sql += " AND next_attempt_at <= ?"
                params.append(due_by)
            sql += " ORDER BY id LIMIT ?"
            params.append(limit)
            return [self._outbox_item(row) for row in conn.execute(sql, params).fetchall()]

        return await self.run(work)

    async def outbox_next_due(self) -> float | None:
        """Return the earliest ``next_attempt_at`` of all unsent reports, or None."""

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute("SELECT MIN(next_attempt_at) AS due FROM outbox WHERE sent_at IS NULL").fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)

    async def outbox_question_state(self, item_id: int) -> str:
        """Say whether an unsent question may still go out, read in one transaction.

        ``"current"``: it is stored and unsent and its commission waits.
        ``"gone"``: it was removed or sent already. ``"stale"``: it is still
        stored, but its commission no longer waits.
        """

        def work(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT c.status AS status FROM outbox o LEFT JOIN commissions c ON c.id = o.commission_id "
                "WHERE o.id = ? AND o.sent_at IS NULL",
                (item_id,),
            ).fetchone()
            if row is None:
                return "gone"
            return "current" if row["status"] == "waiting_user" else "stale"

        return await self.run(work)

    async def outbox_drop(self, item_id: int) -> None:
        """Remove an unsent report that is out of date."""
        await self.run(lambda conn: conn.execute("DELETE FROM outbox WHERE id = ? AND sent_at IS NULL", (item_id,)))

    async def outbox_mark_sent(self, item_id: int) -> None:
        await self.run(
            lambda conn: conn.execute(
                "UPDATE outbox SET sent_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
                (self._clock(), item_id),
            )
            and None
        )

    async def outbox_mark_failed(self, item_id: int, error: str, next_attempt_at: float) -> None:
        await self.run(
            lambda conn: conn.execute(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ?, next_attempt_at = ? WHERE id = ?",
                (error, next_attempt_at, item_id),
            )
            and None
        )

    # -- cron jobs --------------------------------------------------------

    def _note_cron_claim(
        self,
        job: CronJob | None,
        *,
        bump_user_edit: bool = False,
        bump_manual_disable: bool = False,
    ) -> None:
        if job is not None:
            prev = self._cron_claims.get(job.id)
            edit_rev = (prev[4] if prev is not None else 0) + (1 if bump_user_edit else 0)
            disable_rev = (prev[5] if prev is not None else 0) + (1 if bump_manual_disable else 0)
            self._cron_claims[job.id] = (
                job.claim_token,
                job.schedule_revision,
                job.expires_at,
                bool(job.enabled),
                edit_rev,
                disable_rev,
            )

    def _seed_cron_claim(self, job: CronJob | None) -> None:
        if job is not None:
            self._cron_claims.setdefault(
                job.id, (job.claim_token, job.schedule_revision, job.expires_at, bool(job.enabled), 0, 0)
            )

    def cron_user_edit_rev(self, job_id: str) -> int | None:
        """Return the current user schedule/enabled edit revision cached for ``job_id``, or None."""
        state = self._cron_claims.get(job_id)
        return None if state is None else state[4]

    def cron_manual_disable_rev(self, job_id: str) -> int | None:
        """Return the explicit-disable generation cached for ``job_id``, or None."""
        state = self._cron_claims.get(job_id)
        return None if state is None else state[5]

    def cron_claim_live(
        self, job_id: str, claim_token: str | None, schedule_revision: int, now: float
    ) -> bool:
        """Synchronously check whether a committed cron claim still exists, matches revision, and is unexpired."""
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        cur_token, cur_rev, cur_expires, _cur_enabled, _cur_edit_rev, _cur_disable_rev = state
        if cur_rev != schedule_revision:
            return False
        if claim_token is not None and cur_token != claim_token:
            return False
        if cur_expires is not None and now >= cur_expires:
            return False
        return True

    def cron_queued_live(self, job_id: str, expected_user_edit_rev: int, now: float) -> bool:
        """Synchronously check whether a handed-over queued cron run is still wanted.

        Separates explicit user schedule/enabled edits (``user_edit_rev``) from
        automatic subsequent claims so an earlier queued occurrence is cancelled
        when the job is deleted, explicitly disabled, rescheduled, or expired,
        but is not cancelled merely because a later automatic tick claimed the
        final occurrence before ``expires_at``.
        """
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        _cur_token, _cur_rev, cur_expires, _cur_enabled, cur_edit_rev, _cur_disable_rev = state
        if cur_edit_rev != expected_user_edit_rev:
            return False
        if cur_expires is not None and now >= cur_expires:
            return False
        return True

    def cron_manual_queued_live(self, job_id: str, expected_disable_rev: int | None) -> bool:
        """Check whether a queued manual ``run_now`` commission is still wanted.

        Allows running a job that was already disabled before ``run_now`` was
        invoked, while permanently cancelling it if the job is deleted or
        explicitly disabled after being queued (even if re-enabled later).
        """
        state = self._cron_claims.get(job_id)
        if state is None:
            return False
        _cur_token, _cur_rev, _cur_expires, _cur_enabled, _cur_edit_rev, cur_disable_rev = state
        if expected_disable_rev is not None and cur_disable_rev != expected_disable_rev:
            return False
        return True

    def cron_exists_cached(self, job_id: str) -> bool:
        """Return whether a cron job id is currently present in the committed in-memory cache."""
        return job_id in self._cron_claims

    async def cron_create(self, *, max_jobs: int | None = None, **values: Any) -> CronJob:
        """Persist a new scheduled cron job, optionally enforcing ``max_jobs`` atomically."""
        unknown = set(values) - set(_CRON_COLUMNS)
        if unknown:
            raise ValueError(f"unknown cron job fields: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> CronJob:
            if max_jobs is not None:
                count_row = conn.execute("SELECT COUNT(*) AS n FROM cron_jobs").fetchone()
                if count_row is not None and int(count_row["n"]) >= max_jobs:
                    raise ValueError("too_many_jobs")
            now = self._clock()
            row: dict[str, Any] = {name: None for name in _CRON_COLUMNS}
            row.update(
                id=new_cron_job_id(),
                name="",
                schedule="",
                recurring=1,
                prompt="",
                lanlan_name="",
                delivery="passive",
                jitter_seconds=0.0,
                enabled=1,
                created_at=now,
                updated_at=now,
                last_status="",
                missed_count=0,
                catch_up=1,
                revision=0,
                schedule_revision=0,
                claim_token=None,
            )
            row.update(values)
            row["recurring"] = 1 if row["recurring"] else 0
            row["enabled"] = 1 if row["enabled"] else 0
            row["catch_up"] = 1 if row["catch_up"] else 0
            row["revision"] = int(row.get("revision") or 0)
            row["schedule_revision"] = int(row.get("schedule_revision") or 0)
            columns = ", ".join(_CRON_COLUMNS)
            marks = ", ".join("?" for _ in _CRON_COLUMNS)
            conn.execute(
                f"INSERT INTO cron_jobs ({columns}) VALUES ({marks})",
                [row[name] for name in _CRON_COLUMNS],
            )
            created = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (row["id"],)).fetchone())
            assert created is not None
            return created

        return await self.run(work, written=self._note_cron_claim)

    async def cron_get(self, job_id: str) -> CronJob | None:
        """Return one cron job by id, or None."""

        def work(conn: sqlite3.Connection) -> CronJob | None:
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(work, written=self._seed_cron_claim)

    async def cron_list(
        self, *, lanlan_name: str | None = None, enabled_only: bool = False, limit: int = 200
    ) -> list[CronJob]:
        """Return persisted cron jobs, newest first."""

        def work(conn: sqlite3.Connection) -> list[CronJob]:
            clauses: list[str] = []
            params: list[Any] = []
            if lanlan_name is not None:
                clauses.append("lanlan_name = ?")
                params.append(lanlan_name)
            if enabled_only:
                clauses.append("enabled = 1")
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = conn.execute(
                f"SELECT * FROM cron_jobs{where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [job for row in rows if (job := _cron_job(row)) is not None]

        return await self.run(work, written=lambda jobs: [self._seed_cron_claim(j) for j in jobs] and None)

    async def cron_count(self) -> int:
        """Return total number of stored cron jobs."""

        def work(conn: sqlite3.Connection) -> int:
            row = conn.execute("SELECT COUNT(*) AS n FROM cron_jobs").fetchone()
            return int(row["n"]) if row is not None else 0

        return await self.run(work)

    async def cron_update(
        self,
        job_id: str,
        *,
        clear_claim_token: str | None = None,
        only_if_dispatching_status: bool = False,
        preserve_claim: bool = False,
        expected_revision: int | None = None,
        explicit_disable: bool | None = None,
        **changes: Any,
    ) -> CronJob | None:
        """Update allowed fields on a cron job; return the updated job or None if missing.

        When ``expected_revision`` is provided, raises ``CronRevisionConflict`` if
        the row still exists but was modified concurrently.
        """
        unknown = set(changes) - _CRON_UPDATABLE
        if unknown:
            raise ValueError(f"cron job fields that cannot be updated: {sorted(unknown)}")

        schedule_edit = bool(set(changes) & _CRON_SCHEDULE_FIELDS) and not preserve_claim
        is_explicit_disable = (
            bool(explicit_disable)
            if explicit_disable is not None
            else (("enabled" in changes) and (not bool(changes["enabled"])) and (not preserve_claim))
        )

        def work(conn: sqlite3.Connection) -> CronJob | None:
            if not conn.execute("SELECT 1 FROM cron_jobs WHERE id = ?", (job_id,)).fetchone():
                return None
            updates = dict(changes)
            for flag in ("recurring", "enabled", "catch_up"):
                if flag in updates:
                    updates[flag] = 1 if updates[flag] else 0
            updates["updated_at"] = self._clock()
            dispatch_cond = "last_status = 'dispatching'"
            dispatch_cond_params: list[Any] = []
            if clear_claim_token is not None:
                dispatch_cond = "last_status = 'dispatching' AND claim_token = ?"
                dispatch_cond_params = [clear_claim_token]
            set_clauses: list[str] = []
            set_params: list[Any] = []
            for col, val in updates.items():
                if only_if_dispatching_status and col in ("last_status", "last_commission_id", "last_run_at"):
                    set_clauses.append(f"{col} = CASE WHEN {dispatch_cond} THEN ? ELSE {col} END")
                    set_params.extend([*dispatch_cond_params, val])
                else:
                    set_clauses.append(f"{col} = ?")
                    set_params.append(val)
            if schedule_edit:
                set_clauses.append("claim_token = NULL")
            elif clear_claim_token is not None:
                set_clauses.append("claim_token = CASE WHEN claim_token = ? THEN NULL ELSE claim_token END")
                set_params.append(clear_claim_token)
            set_clauses.append("revision = revision + 1")
            if schedule_edit:
                set_clauses.append("schedule_revision = schedule_revision + 1")
            assignments = ", ".join(set_clauses)
            if expected_revision is not None:
                cursor = conn.execute(
                    f"UPDATE cron_jobs SET {assignments} WHERE id = ? AND revision = ?",
                    [*set_params, job_id, int(expected_revision)],
                )
                if cursor.rowcount != 1:
                    if conn.execute("SELECT 1 FROM cron_jobs WHERE id = ?", (job_id,)).fetchone() is None:
                        return None
                    raise CronRevisionConflict(job_id)
            else:
                conn.execute(
                    f"UPDATE cron_jobs SET {assignments} WHERE id = ?",
                    [*set_params, job_id],
                )
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(
            work,
            written=lambda updated: self._note_cron_claim(
                updated, bump_user_edit=schedule_edit, bump_manual_disable=is_explicit_disable
            ),
        )

    async def cron_claim(
        self,
        job_id: str,
        *,
        expected_next_run_at: float | None,
        expected_updated_at: float,
        expected_revision: int | None = None,
        claim_token: str | None = None,
        **changes: Any,
    ) -> CronJob | None:
        """Atomically claim and update an enabled due cron job matching its observed schedule.

        Returns the updated ``CronJob`` when the row still exists, is enabled,
        and still carries ``expected_next_run_at``, ``expected_updated_at``,
        and (when provided) ``expected_revision``; returns ``None`` if the job
        was deleted, disabled, or modified since the due query ran.
        """
        unknown = set(changes) - _CRON_UPDATABLE
        if unknown:
            raise ValueError(f"cron job fields that cannot be updated: {sorted(unknown)}")

        def work(conn: sqlite3.Connection) -> CronJob | None:
            updates = dict(changes)
            for flag in ("recurring", "enabled", "catch_up"):
                if flag in updates:
                    updates[flag] = 1 if updates[flag] else 0
            updates["claim_token"] = claim_token
            updates["updated_at"] = self._clock()
            assignments = ", ".join(
                [*(f"{col} = ?" for col in updates), "revision = revision + 1", "schedule_revision = schedule_revision + 1"]
            )
            if expected_next_run_at is None:
                where = "id = ? AND enabled = 1 AND next_run_at IS NULL AND updated_at = ?"
                params: list[Any] = [*updates.values(), job_id, float(expected_updated_at)]
            else:
                where = "id = ? AND enabled = 1 AND next_run_at = ? AND updated_at = ?"
                params = [*updates.values(), job_id, float(expected_next_run_at), float(expected_updated_at)]
            if expected_revision is not None:
                where += " AND revision = ?"
                params.append(int(expected_revision))
            cursor = conn.execute(f"UPDATE cron_jobs SET {assignments} WHERE {where}", params)
            if cursor.rowcount != 1:
                return None
            return _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())

        return await self.run(work, written=self._note_cron_claim)

    async def cron_restore_claim(
        self,
        job_id: str,
        *,
        claim_token: str,
        claimed_schedule_revision: int,
        enabled: bool,
        next_run_at: float | None,
        last_run_at: float | None,
        last_status: str,
        missed_count: int,
        only_if_expired_at: float | None = None,
    ) -> bool:
        """Atomically undo an unstarted claim unless schedule/enabled changed concurrently.

        Preserves any successful manual dispatch record (``last_run_at``,
        ``last_commission_id``, ``last_status``) written while the claim was
        active. When ``only_if_expired_at`` is given, finalizes the job as
        expired only if the authoritative ledger row is still expired at that
        timestamp; if the user extended ``expires_at`` concurrently, returns
        False without stripping ``claim_token`` so the caller can restore the
        schedule instead.
        """

        def work(conn: sqlite3.Connection) -> tuple[bool, CronJob | None]:
            now = self._clock()
            where = "id = ? AND claim_token = ? AND schedule_revision = ?"
            where_params: list[Any] = [job_id, claim_token, int(claimed_schedule_revision)]
            if only_if_expired_at is not None:
                where += " AND expires_at IS NOT NULL AND expires_at <= ?"
                where_params.append(float(only_if_expired_at))
            cursor = conn.execute(
                "UPDATE cron_jobs SET enabled = ?, next_run_at = ?, missed_count = ?, claim_token = NULL, "
                "last_run_at = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_run_at END, "
                "last_status = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_status END, "
                "updated_at = ?, revision = revision + 1, schedule_revision = schedule_revision + 1 "
                f"WHERE {where}",
                [
                    1 if enabled else 0,
                    next_run_at,
                    int(missed_count),
                    last_run_at,
                    last_status,
                    now,
                    *where_params,
                ],
            )
            if cursor.rowcount == 1:
                latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
                return True, latest
            if only_if_expired_at is not None:
                # If our claim still owns the row, expires_at was extended concurrently:
                # leave claim_token intact so the caller restores the original due time.
                still_ours = conn.execute(
                    "SELECT 1 FROM cron_jobs WHERE id = ? AND claim_token = ? AND schedule_revision = ?",
                    (job_id, claim_token, int(claimed_schedule_revision)),
                ).fetchone()
                if still_ours is not None:
                    latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
                    return False, latest
            # Schedule changed concurrently (e.g. user disabled or rescheduled);
            # keep user schedule intact but release our claim token and clear
            # any lingering 'dispatching' marker.
            conn.execute(
                "UPDATE cron_jobs SET claim_token = NULL, "
                "last_run_at = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_run_at END, "
                "last_status = CASE WHEN last_status = 'dispatching' THEN ? ELSE last_status END, "
                "updated_at = ?, revision = revision + 1 "
                "WHERE id = ? AND (claim_token = ? OR (claim_token IS NULL AND last_status = 'dispatching'))",
                [last_run_at, last_status, now, job_id, claim_token],
            )
            latest = _cron_job(conn.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,)).fetchone())
            return False, latest

        def _after_restore(outcome: tuple[bool, CronJob | None]) -> None:
            latest = outcome[1]
            if latest is None:
                self._cron_claims.pop(job_id, None)
            else:
                self._note_cron_claim(latest)

        applied, _latest = await self.run(work, written=_after_restore)
        return applied

    async def cron_delete(self, job_id: str) -> bool:
        """Delete a cron job by id; return True if a row was removed."""

        def work(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute("DELETE FROM cron_jobs WHERE id = ?", (job_id,))
            return cursor.rowcount > 0

        return await self.run(work, written=lambda deleted: self._cron_claims.pop(job_id, None) if deleted else None)

    async def cron_due(self, now: float, *, limit: int = 50) -> list[CronJob]:
        """Return enabled cron jobs whose ``next_run_at`` is due by ``now``."""

        def work(conn: sqlite3.Connection) -> list[CronJob]:
            rows = conn.execute(
                "SELECT * FROM cron_jobs WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ? "
                "ORDER BY next_run_at ASC LIMIT ?",
                (float(now), limit),
            ).fetchall()
            return [job for row in rows if (job := _cron_job(row)) is not None]

        return await self.run(work, written=lambda jobs: [self._seed_cron_claim(j) for j in jobs] and None)

    async def cron_next_due(self) -> float | None:
        """Return the earliest ``next_run_at`` among enabled cron jobs, or None."""

        def work(conn: sqlite3.Connection) -> float | None:
            row = conn.execute(
                "SELECT MIN(next_run_at) AS due FROM cron_jobs WHERE enabled = 1 AND next_run_at IS NOT NULL"
            ).fetchone()
            return None if row is None or row["due"] is None else float(row["due"])

        return await self.run(work)

    # -- commission archives & tool-call reads --------------------------------

    @staticmethod
    def _read_latest_tool_calls_conn(
        conn: sqlite3.Connection, commission_id: str, events_each: int
    ) -> tuple[dict[str, Any], ...]:
        """Read the latest ``tool_start`` payloads for ``commission_id`` (newest first) with settlement flags."""
        raw_events = conn.execute(
            "SELECT type, payload FROM (SELECT seq, type, payload FROM events WHERE commission_id = ? "
            "ORDER BY seq DESC LIMIT ?) WHERE type IN ('tool_start', 'tool_end') ORDER BY seq DESC",
            (commission_id, max(1, int(events_each))),
        ).fetchall()
        end_errors: dict[str, bool] = {}
        started_calls: list[dict[str, Any]] = []
        for row in raw_events:
            payload = _load(row["payload"])
            if not isinstance(payload, dict):
                continue
            if row["type"] == "tool_end":
                call_id = str(payload.get("tool_call_id") or "")
                if call_id and call_id not in end_errors:
                    end_errors[call_id] = bool(payload.get("is_error"))
            elif row["type"] == "tool_start":
                call_id = str(payload.get("tool_call_id") or "")
                if call_id:
                    payload = dict(payload)
                    if call_id in end_errors:
                        payload["_settled"] = True
                        payload["_is_error"] = end_errors[call_id]
                    else:
                        payload["_settled"] = False
                started_calls.append(payload)
        return tuple(started_calls)

    async def latest_tool_calls(
        self, commission_id: str, *, limit: int | None = None
    ) -> tuple[dict[str, Any], ...]:
        """Return the latest ``tool_start`` events of one commission (newest first) for HUD ``doing``."""
        from config.nekopower_settings import BOARD_DOING_EVENTS

        events_each = BOARD_DOING_EVENTS if limit is None else max(1, int(limit))
        return await self.run(
            lambda conn: self._read_latest_tool_calls_conn(conn, commission_id, events_each)
        )

    @staticmethod
    def _read_latest_milestone_conn(conn: sqlite3.Connection, commission_id: str) -> str:
        """Read the summary of the latest ``progress`` report of ``commission_id``; empty for none."""
        found_at, summary = None, ""
        # Newest first, and no further back than the first that says something: the
        # reports of a commission are few, however many rounds it went through.
        for row in conn.execute(
            "SELECT seq, payload FROM events WHERE commission_id = ? AND type = 'report' ORDER BY seq DESC",
            (commission_id,),
        ):
            payload = _load(row["payload"])
            if payload.get("status") != "progress":
                continue
            summary = " ".join(str(payload.get("summary") or "").split())
            if summary:
                found_at = row["seq"]
                break
        if found_at is None:
            return ""
        # Taken up again since, after it was over, at once or by way of the queue: what
        # was reported before was of the work before. (Stuck and taken up again is the
        # same work going on.) Only the changes of status since it are looked at.
        for row in conn.execute(
            "SELECT payload FROM events WHERE commission_id = ? AND type = 'status' AND seq > ?",
            (commission_id, found_at),
        ):
            if _load(row["payload"]).get("from") in ("done", "failed", "cancelled"):
                return ""
        return summary

    async def latest_milestone(self, commission_id: str) -> str:
        """Return the latest milestone a commission's task agent reported while it went on working; empty for none.

        That is the summary of its latest ``report`` with status
        ``progress``, as the HUD and a query tell where the work is at;
        none where the commission was over and taken up again since.
        """
        return await self.run(lambda conn: self._read_latest_milestone_conn(conn, commission_id))

    def _save_archive_full_result_conn(
        self,
        conn: sqlite3.Connection,
        commission_id: str,
        *,
        full_result: str | None = None,
        truncated: bool | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        preserve_existing_full_result: bool = False,
        prepend_to_existing_full_result: bool = False,
    ) -> CommissionArchive:
        from config.nekopower_settings import COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES
        from nekopower.host.commission_archive import truncate_utf8_bytes

        now = self._clock()
        existing = conn.execute(
            "SELECT * FROM commission_archives WHERE commission_id = ?",
            (commission_id,),
        ).fetchone()
        existing_full = existing["full_result"] if existing is not None else None
        if full_result is not None and not (preserve_existing_full_result and existing_full):
            if prepend_to_existing_full_result and existing_full:
                full_result = f"{full_result}\n\n{existing_full}"
                truncated = truncated or bool(existing["full_result_truncated"])
            bounded_text, cut = truncate_utf8_bytes(full_result, COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES)
            is_truncated = 1 if (cut or bool(truncated)) else 0
        elif existing is not None:
            bounded_text = existing["full_result"]
            is_truncated = int(existing["full_result_truncated"] or 0)
        else:
            bounded_text = None
            is_truncated = 0

        if artifacts is not None:
            artifacts_json = _dump([dict(item) for item in artifacts if isinstance(item, dict)])
        elif existing is not None:
            artifacts_json = existing["artifacts_json"]
        else:
            artifacts_json = None

        if existing is None:
            conn.execute(
                "INSERT INTO commission_archives "
                "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                "VALUES (?, ?, ?, NULL, 0, NULL, NULL, ?, ?)",
                (commission_id, bounded_text, is_truncated, artifacts_json, now),
            )
        else:
            conn.execute(
                "UPDATE commission_archives SET full_result = ?, full_result_truncated = ?, "
                "artifacts_json = ?, updated_at = ? WHERE commission_id = ?",
                (bounded_text, is_truncated, artifacts_json, now, commission_id),
            )
        row = conn.execute(
            "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
        ).fetchone()
        archive = _commission_archive(row)
        assert archive is not None
        return archive

    async def save_commission_full_result(
        self,
        commission_id: str,
        full_result: str,
        *,
        truncated: bool | None = None,
        artifacts: list[dict[str, Any]] | None = None,
    ) -> CommissionArchive:
        """Persist bounded ``full_result`` (up to 256 KB) in ``commission_archives``."""
        return await self.run(
            lambda conn: self._save_archive_full_result_conn(
                conn,
                commission_id,
                full_result=full_result,
                truncated=truncated,
                artifacts=artifacts,
            )
        )

    async def save_commission_plan_copy(
        self,
        commission_id: str,
        plan_copy: str,
        *,
        approved_at: float | None = None,
        approved: bool = False,
    ) -> CommissionArchive:
        """Persist a bounded ``plan_copy`` (up to 256 KB) in ``commission_archives``.

        Called both when ``exit_plan_mode`` submits a plan (``approved_at=None``)
        and when the user approves it (passing ``approved=True`` or an explicit
        ``approved_at`` timestamp) so the archived plan reflects any edits made
        before approval and cannot be overwritten by later plans in the session.
        """
        from config.nekopower_settings import COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES
        from nekopower.host.commission_archive import truncate_utf8_bytes

        bounded_plan, cut = truncate_utf8_bytes(plan_copy, COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES)
        is_truncated = 1 if cut else 0

        def work(conn: sqlite3.Connection) -> CommissionArchive:
            now = self._clock()
            resolved_approved_at = float(approved_at) if approved_at is not None else (now if approved else None)
            existing = conn.execute(
                "SELECT 1 FROM commission_archives WHERE commission_id = ?",
                (commission_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO commission_archives "
                    "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                    "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                    "VALUES (?, NULL, 0, ?, ?, ?, NULL, NULL, ?)",
                    (commission_id, bounded_plan, is_truncated, resolved_approved_at, now),
                )
            else:
                conn.execute(
                    "UPDATE commission_archives SET plan_copy = ?, plan_truncated = ?, "
                    "plan_approved_at = ?, updated_at = ? WHERE commission_id = ?",
                    (bounded_plan, is_truncated, resolved_approved_at, now, commission_id),
                )
            row = conn.execute(
                "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
            ).fetchone()
            archive = _commission_archive(row)
            assert archive is not None
            return archive

        return await self.run(work)

    async def save_commission_diff_relpath(self, commission_id: str, diff_relpath: str) -> CommissionArchive:
        """Record the relative path (under ``<session_dir>``) of a commission's landed diff snapshot."""
        clean_relpath = str(diff_relpath or "").strip()

        def work(conn: sqlite3.Connection) -> CommissionArchive:
            now = self._clock()
            existing = conn.execute(
                "SELECT 1 FROM commission_archives WHERE commission_id = ?",
                (commission_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO commission_archives "
                    "(commission_id, full_result, full_result_truncated, plan_copy, plan_truncated, "
                    "plan_approved_at, diff_relpath, artifacts_json, updated_at) "
                    "VALUES (?, NULL, 0, NULL, 0, NULL, ?, NULL, ?)",
                    (commission_id, clean_relpath, now),
                )
            else:
                conn.execute(
                    "UPDATE commission_archives SET diff_relpath = ?, updated_at = ? WHERE commission_id = ?",
                    (clean_relpath, now, commission_id),
                )
            row = conn.execute(
                "SELECT * FROM commission_archives WHERE commission_id = ?", (commission_id,)
            ).fetchone()
            archive = _commission_archive(row)
            assert archive is not None
            return archive

        return await self.run(work)

    async def get_commission_archive(self, commission_id: str) -> CommissionArchive | None:
        """Return the ``CommissionArchive`` side-table row for ``commission_id``, or None."""
        return await self.run(
            lambda conn: _commission_archive(
                conn.execute(
                    "SELECT * FROM commission_archives WHERE commission_id = ?",
                    (commission_id,),
                ).fetchone()
            )
        )

    async def get_commission_outbox_artifacts(self, commission_id: str) -> list[dict[str, Any]]:
        """Read ``media_artifacts`` from the latest ``task_result`` outbox row for ``commission_id``."""

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT payload FROM outbox WHERE commission_id = ? AND kind = 'task_result' ORDER BY id DESC LIMIT 4",
                (commission_id,),
            ).fetchall()
            for row in rows:
                payload = _load(row["payload"])
                if isinstance(payload, dict) and isinstance(payload.get("media_artifacts"), list):
                    items = [dict(item) for item in payload["media_artifacts"] if isinstance(item, dict)]
                    if items:
                        return items
            return []

        return await self.run(work)

    async def get_commission_archive_flags(self, commission_ids: Iterable[str]) -> dict[str, dict[str, bool]]:
        """Return ``{commission_id: {has_plan, has_diff, has_artifacts}}`` for the given ids."""
        wanted = sorted({str(cid) for cid in commission_ids if cid})
        if not wanted:
            return {}

        def work(conn: sqlite3.Connection) -> dict[str, dict[str, bool]]:
            flags: dict[str, dict[str, bool]] = {}
            for start in range(0, len(wanted), 400):
                part = wanted[start : start + 400]
                marks = ", ".join("?" for _ in part)
                rows = conn.execute(
                    f"SELECT commission_id, plan_copy, diff_relpath, artifacts_json "
                    f"FROM commission_archives WHERE commission_id IN ({marks})",
                    part,
                ).fetchall()
                for row in rows:
                    cid = str(row["commission_id"])
                    has_artifacts = False
                    raw_art = row["artifacts_json"]
                    if isinstance(raw_art, str) and raw_art not in ("", "[]", "null"):
                        try:
                            loaded = json.loads(raw_art)
                            has_artifacts = isinstance(loaded, list) and bool(loaded)
                        except ValueError:
                            has_artifacts = False
                    flags[cid] = {
                        "has_plan": bool(row["plan_copy"]),
                        "has_diff": bool(row["diff_relpath"]),
                        "has_artifacts": has_artifacts,
                    }
            return flags

        return await self.run(work)

    async def get_channel_binding_by_session(self, session_id: str) -> ChannelBinding | None:
        """Return the ``ChannelBinding`` bound to ``session_id``, or None."""
        clean = str(session_id or "").strip()
        if not clean:
            return None

        def work(conn: sqlite3.Connection) -> ChannelBinding | None:
            row = conn.execute(
                "SELECT * FROM channel_bindings WHERE session_id = ?",
                (clean,),
            ).fetchone()
            return _channel_binding(row) if row is not None else None

        return await self.run(work)

    async def enqueue_owner_inbox(
        self,
        lanlan_name: str,
        body: str,
        *,
        source_kind: str = "channel_consolidation",
        source_channel: str = "",
        source_label: str = "",
        ttl_seconds: float | None = None,
        max_views: int | None = None,
        dedup_seconds: float = 3_600.0,
    ) -> dict[str, Any] | None:
        """Enqueue one bounded ``for_owner`` item into ``owner_inbox_messages`` with deduplication."""
        import hashlib
        from config import nekopower_settings as settings

        clean_name = str(lanlan_name or "").strip()
        clean_body = " ".join(str(body or "").split())[:600]
        if not clean_name or not clean_body:
            return None
        ttl = (
            float(ttl_seconds)
            if ttl_seconds is not None and float(ttl_seconds) > 0
            else float(settings.MESSENGER_OWNER_INBOX_TTL_SECONDS)
        )
        views_cap = max(
            1,
            int(max_views if max_views is not None else settings.MESSENGER_OWNER_INBOX_MAX_VIEWS),
        )
        dedup_hash = hashlib.sha256(f"{clean_name}|{clean_body}".encode("utf-8")).hexdigest()[:32]

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            now = float(self._clock())
            existing = conn.execute(
                "SELECT id, created_at FROM owner_inbox_messages "
                "WHERE lanlan_name = ? AND dedup_hash = ? AND acked_at IS NULL "
                "AND expires_at > ? AND created_at >= ? "
                "ORDER BY id DESC LIMIT 1",
                (clean_name, dedup_hash, now, now - max(0.0, float(dedup_seconds))),
            ).fetchone()
            if existing is not None:
                return {"id": int(existing["id"]), "duplicate": True}
            cur = conn.execute(
                "INSERT INTO owner_inbox_messages "
                "(lanlan_name, source_kind, source_channel, source_label, body, "
                "created_at, expires_at, view_count, max_views, dedup_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    clean_name,
                    str(source_kind or "channel_consolidation")[:48],
                    str(source_channel or "")[:128],
                    str(source_label or "")[:64],
                    clean_body,
                    now,
                    now + ttl,
                    views_cap,
                    dedup_hash,
                ),
            )
            row_id = int(cur.lastrowid or 0)
            # Keep pending inbox bounded as a 20-item FIFO ring buffer per character so offline
            # accumulation never deadlocks consolidation; expire evicted items instead of setting
            # ``acked_at`` so ``acked_at`` strictly records confirmed delivery.
            conn.execute(
                "UPDATE owner_inbox_messages SET expires_at = ? "
                "WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? AND id NOT IN ("
                "  SELECT id FROM owner_inbox_messages "
                "  WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? "
                "  ORDER BY id DESC LIMIT 20"
                ")",
                (now, clean_name, now, clean_name, now),
            )
            return {"id": row_id, "duplicate": False}

        return await self.run(work)

    async def peek_owner_inbox(self, lanlan_name: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Peek pending ``for_owner`` notes without consuming delivery attempts.

        Uncommitted / ``[PASS]`` proactive turns never exhaust queued notes; items stay
        queued until ``ack_owner_inbox`` confirms a delivered turn or ``expires_at`` passes.
        """
        clean_name = str(lanlan_name or "").strip()
        if not clean_name:
            return []
        capped = max(1, min(int(limit), 10))

        def work(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            now = float(self._clock())
            rows = conn.execute(
                "SELECT id, lanlan_name, source_kind, source_channel, source_label, body, "
                "created_at, expires_at, view_count, max_views "
                "FROM owner_inbox_messages "
                "WHERE lanlan_name = ? AND acked_at IS NULL AND expires_at > ? "
                "ORDER BY id ASC LIMIT ?",
                (clean_name, now, capped),
            ).fetchall()
            if not rows:
                return []
            return [
                {
                    "id": int(r["id"]),
                    "lanlan_name": str(r["lanlan_name"]),
                    "source_kind": str(r["source_kind"]),
                    "source_channel": str(r["source_channel"]),
                    "source_label": str(r["source_label"]),
                    "body": str(r["body"]),
                    "created_at": float(r["created_at"]),
                    "expires_at": float(r["expires_at"]),
                    "view_count": int(r["view_count"]),
                    "max_views": int(r["max_views"]),
                }
                for r in rows
            ]

        return await self.run(work)

    async def ack_owner_inbox(self, lanlan_name: str, item_ids: Iterable[int]) -> int:
        """Mark ``for_owner`` items delivered/acked ONLY after a non-[PASS] proactive turn delivered."""
        clean_name = str(lanlan_name or "").strip()
        clean_ids = sorted({int(i) for i in (item_ids or ()) if isinstance(i, int) and not isinstance(i, bool) and i > 0})
        if not clean_name or not clean_ids:
            return 0

        def work(conn: sqlite3.Connection) -> int:
            now = float(self._clock())
            marks = ", ".join("?" for _ in clean_ids)
            cur = conn.execute(
                f"UPDATE owner_inbox_messages SET delivered_at = ?, acked_at = ? "
                f"WHERE lanlan_name = ? AND acked_at IS NULL AND id IN ({marks})",
                (now, now, clean_name, *clean_ids),
            )
            return int(cur.rowcount or 0)

        return await self.run(work)

    async def side_answer_record_and_check(
        self,
        *,
        from_session: str,
        from_commission: str | None,
        question: str,
        max_per_hour: int,
    ) -> tuple[int | None, str, float]:
        """Enforce the GLOBAL hourly rate limit and audit a ``side_answer`` call inside ``messages``.

        The cap is counted across every requester (``from_session`` is audit-only) so it matches the
        ``side_answer_max_per_hour`` limit that is registered with ``scope="global"``.
        """
        import hashlib

        clean_from = str(from_session or "").strip()
        clean_q = str(question or "").strip()
        cap = max(1, int(max_per_hour))
        q_hash = hashlib.sha256(clean_q.encode("utf-8")).hexdigest()[:32]

        def work(conn: sqlite3.Connection) -> tuple[int | None, str, float]:
            now = float(self._clock())
            window_start = now - 3_600.0
            rows = conn.execute(
                "SELECT created_at FROM messages "
                "WHERE kind = 'side_answer' AND status != 'void' AND created_at > ? "
                "ORDER BY created_at ASC",
                (window_start,),
            ).fetchall()
            if len(rows) >= cap:
                # The slot that actually frees up is the (len - cap)-th oldest request: when the cap was
                # lowered below the current count, waiting for the oldest alone would still be refused.
                releasing = float(rows[len(rows) - cap]["created_at"])
                wait = max(1.0, (releasing + 3_600.0) - now)
                return None, "hourly_limit", wait
            cur = conn.execute(
                "INSERT INTO messages "
                "(from_session, from_commission, to_session, kind, body, body_hash, depth, "
                "notify_when_done, status, status_reason, created_at, delivered_at) "
                "VALUES (?, ?, 'main', 'side_answer', ?, ?, 1, 0, 'delivered', '', ?, ?)",
                (clean_from, from_commission, clean_q, q_hash, now, now),
            )
            return int(cur.lastrowid or 0), "", 0.0

        return await self.run(work)
