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
* ``to_tell``     - what is to be said to a commission's task agent, until that
  one has it. Written before anyone is told that it will be passed on. See
  ``ToTell``.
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

Package layout (split from the former single-file ``nekopower/host/ledger.py``;
the import path ``nekopower.host.ledger`` is unchanged):

- ``schema``: SQLite schema DDL, constants, dataclasses, row decoders, pure helpers,
  package logger, and ``SchemaLifecycleMixin`` (listeners, connection setup,
  migrations, reconcile, stop-owed sidecar, and single-writer executor transactions).
- ``commissions``: ``CommissionsMixin`` (channel bindings, commissions lifecycle,
  usage accounting, and periodic cron jobs).
- ``sessions``: ``SessionsMixin`` (sessions, project staffing, git worktrees,
  presets/models/cards/board queries, and durable task agents).
- ``events``: ``EventsMixin`` (resting, cross-session messages, wake requests,
  compaction, event logs and space-taint checks, timeline, outbox, commission
  archives, owner inbox, and side-answer deduplication).
- ``__init__``: compatibility facade re-exporting all original top-level names and
  assembling ``Ledger`` from the five domain mixins.
"""

from __future__ import annotations

import asyncio  # noqa: F401
import json  # noqa: F401
import logging  # noqa: F401
import math  # noqa: F401
import os  # noqa: F401
import sqlite3  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import uuid  # noqa: F401
from collections.abc import Callable, Iterable  # noqa: F401
from concurrent.futures import ThreadPoolExecutor  # noqa: F401
from dataclasses import dataclass, field, fields, replace  # noqa: F401
from pathlib import Path  # noqa: F401
from typing import Any, TypeVar  # noqa: F401

from nekopower.host import call_audit, growth  # noqa: F401
from nekopower.host.inbound_state import (  # noqa: F401
    INBOUND_STATE_COLUMNS,
    INBOUND_STATE_INDEXES,
    backfill_inbound_state_conn,
)
from nekopower.host.paths import same_directory  # noqa: F401
from nekopower.host.timeline import (  # noqa: F401
    parse_cursor,
    question_text,
    read_before,
    read_timeline,
    read_waits,
)

# Re-exports from ``schema`` so existing imports and monkeypatches on
# ``nekopower.host.ledger.<attr>`` keep working unchanged.
#
# Rebind/monkeypatch semantics: ``Ledger`` methods live in the five domain
# mixin modules, whose globals resolve against their own module dicts.
# Configurable/hookable facade symbols (AS_OPENED, _ADDED_COLUMNS, _ADDED_SESSION_COLUMNS, _AGENTS_SINCE_VERSION, _BUSY_TIMEOUT_SECONDS, _INBOUND_STATE_SINCE_VERSION, _LEADERS_SINCE_VERSION, _NO_READS_SINCE_VERSION, _PRESETS_SINCE_VERSION, _SCHEMA, _SCHEMA_VERSION, _SESSIONS_SINCE_VERSION, _TO_TELL_SINCE_VERSION, _covers, _hour_used, backfill_inbound_state_conn, body_hash, call_audit, extract_capability_target, growth, is_external_taint_tool, new_commission_id, new_cron_job_id, new_session_id, parse_cursor, question_text, read_before, read_timeline, read_waits, same_directory, session_idle_lifetime, sqlite3)
# are therefore read late via ``_ledger_facade.<attr>`` across all five
# submodules (including helper-to-helper reads in ``schema``). When adding
# a new facade patch target in tests, route its read points through
# ``_ledger_facade`` the same way; ``test_ledger_package_contracts.py``
# enforces this across the package.
from .schema import (  # noqa: F401
    logger,
    T,
    STATUSES,
    ACTIVE_STATUSES,
    RUNNING_STATUSES,
    UNDER_WAY_STATUSES,
    ENDED_STATUSES,
    _ENDED_MARKS,
    ALLOWED_TRANSITIONS,
    FINAL_STATUSES,
    SESSION_STATUSES,
    LIVE_SESSION_STATUSES,
    SESSION_KIND_DIALOGUE,
    SESSION_KIND_OUTSIDE,
    SESSION_KINDS,
    PRESET_CHANGED_KINDS,
    PRESET_CHANGERS,
    AGENT_KINDS,
    SHELVED_KINDS,
    SHELVED,
    AGENT_EVENT_KINDS,
    JOURNAL_ONLY_EVENT_TYPES,
    JOURNAL_ONLY_PAYLOAD_KEYS,
    SESSION_ROWS_PREFIX,
    SHOWN_SESSION_COLUMNS,
    PROJECT_KINDS,
    PRESET_OF_KIND,
    CARD_AUTHORS,
    _CARD_STANDING,
    CARD_SELF_WRITTEN,
    CARD_FIELDS,
    SOURCES,
    GIVEN_BY_OTHERS,
    ROUTES,
    MESSAGE_KINDS,
    MESSAGE_STATUSES,
    WAKE_REASONS,
    WAKE_STATUSES,
    TO_TELL_KINDS,
    TO_TELL_BY_THE_USER,
    TO_TELL_STATES,
    QUESTIONS_ANSWERED_IN_WORDS,
    _TO_TELL_KEPT_UNTIL_TAKEN,
    _WAITS_NO_MORE,
    COMMISSION_OVER_REASON,
    OVER_WITH_ANOTHER_REASON,
    SAID_WITH_THE_NEXT_REASON,
    HOST_ENDED_REASON,
    HOST_SHUT_DOWN_REASON,
    _SCHEMA_VERSION,
    _TO_TELL_SINCE_VERSION,
    _INBOUND_STATE_SINCE_VERSION,
    _AGENTS_SINCE_VERSION,
    _NO_READS_SINCE_VERSION,
    _LEADERS_SINCE_VERSION,
    _PRESETS_SINCE_VERSION,
    _SESSIONS_SINCE_VERSION,
    _BUSY_TIMEOUT_SECONDS,
    AS_OPENED,
    _covers,
    _SCHEMA,
    Commission,
    _COMMISSION_COLUMNS,
    _ADDED_COLUMNS,
    _USAGE_COLUMNS,
    _TRUST_TIER_RANK,
    _UPDATABLE,
    Session,
    Agent,
    session_idle_lifetime,
    _AGENT_COLUMNS,
    SEATS,
    _SESSION_COLUMNS,
    _IN_POST,
    _LEADER_OF,
    _ADDED_SESSION_COLUMNS,
    _MODEL_TEXT_COLUMNS,
    _CARD_COLUMNS,
    _SESSION_UPDATABLE,
    _SESSION_GIVEN,
    _PRESET_NAME_MAX,
    SeatChanged,
    _card_author,
    _author_of_nothing,
    _card_line,
    UsageStanding,
    Transition,
    LedgerEvent,
    CommissionArchive,
    OutboxItem,
    Message,
    WakeRequest,
    ToTell,
    SaidTo,
    Resting,
    MessageLimits,
    SessionRow,
    ChannelBinding,
    _CHANNEL_BINDING_COLUMNS,
    BoardRows,
    ShelvedRow,
    Listener,
    LevelTold,
    ReconcileReport,
    new_commission_id,
    new_session_id,
    new_cron_job_id,
    CronJob,
    _CRON_COLUMNS,
    _CRON_UPDATABLE,
    _CRON_SCHEDULE_FIELDS,
    CronRevisionConflict,
    _scan_json_string,
    _extract_top_level_json_name,
    is_external_taint_tool,
    extract_capability_target,
    _cron_job,
    _commission,
    _session,
    _agent,
    _commission_archive,
    _channel_binding,
    TREE_WAITING_FOR_PR,
    TREE_STATES,
    TREE_STATES_PENDING,
    TREE_STATES_LEFT,
    TREE_STATES_WAITING,
    WAITS_IN_TREE_REFUSAL,
    ANOTHER_RUN_REFUSAL,
    TOLD_SINCE_REFUSAL,
    Tree,
    _TREE_COLUMNS,
    _TREE_UPDATABLE,
    _tree,
    _MESSAGE_COLUMNS,
    _WAKE_COLUMNS,
    _TO_TELL_COLUMNS,
    _message,
    _wake,
    _to_tell_row,
    body_hash,
    _hour_used,
    _OPENED_IN,
    _OPENED_YET,
    _CARRIED_IN,
    _dump,
    _load,
)

# Keep the mixin imports below all facade re-exports: each mixin binds
# ``nekopower.host.ledger`` as ``_ledger_facade`` for late-binding reads.
from .schema import SchemaLifecycleMixin
from .commissions import CommissionsMixin
from .sessions import SessionsMixin
from .events import EventsMixin
from .untold import UntoldMixin


class Ledger(SchemaLifecycleMixin, CommissionsMixin, SessionsMixin, EventsMixin, UntoldMixin):
    """Asynchronous face of the ledger file. See the module docstring."""

    # The sessions a task agent's work was done in: its own, and the copies made of them
    # (and of those), in which a commission of one may have been carried on.
    _SESSIONS_OF_AGENT = growth.SESSIONS_OF_AGENT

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
        # Told that rows of ``events`` were written (``subscribe_rows``), and whether the
        # transaction under way on the ledger's thread wrote one.
        self._rows_listeners: list[tuple[Callable[[], None], asyncio.AbstractEventLoop]] = []
        self._wrote_events = False
        # Told that a commission is another session's from here on (``subscribe_moves``), and those
        # the transaction under way on the ledger's thread moved.
        self._moves_listeners: list[Callable[[str, Session, Session], None]] = []
        self._moved: list[tuple[str, Session, Session]] = []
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
        # Of what is only read beside the ledger's thread (``read``): how much of it at a time.
        self._reading = asyncio.Semaphore(2)
        self._closed = False
        # Latest committed cron claim state per job_id: (claim_token, schedule_revision, expires_at, enabled).
        self._cron_claims: dict[str, tuple[str | None, int, float | None, bool, int, int]] = {}
        # Tells this process's rows from those a previous process left behind.
        self.instance = uuid.uuid4().hex
        self.path: Path | None = None
