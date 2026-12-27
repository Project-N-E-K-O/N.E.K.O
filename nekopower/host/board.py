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

"""The board of task agent sessions: what a page that shows them is given.

``Board.view`` returns the sessions grouped by project, one card each::

    {"revision": "...",
     "projects": [{"name", "description", "description_by", "workdir", "archived", "done_today",
                   "members": [card, ...]}],
     "loose": [card, ...]}           # sessions that belong to no project

    card = {"id", "agent_id", "shelved", "level", "name", "kind", "lanlan_name", "runtime", "workdir",
            "preset", "preset_was", "avatar", "label", "description",
            "title", "title_by", "duty", "duty_by", "summary", "summary_by",
            "doing", "state", "leader", "parent", "team", "model", "model_fallback", "model_set",
            "usage", "context_tokens", "last_active_at", "tree",
            "commission": {"id", "title", "status", "started_at", "ask"} | None}

Read from the ledger, the project records and the template files; no
model is asked and no runtime. Not every session is on it (see
``Ledger.board_rows``): a board is for what is going on.

``state`` says how the session stands right now, one of ``STATES``:

* ``compacting``   - the host is having its conversation summed up;
* ``waiting_user`` - the commission in hand waits for the user;
* ``working``      - the commission in hand is being worked on;
* ``idle``         - open in a runtime with nothing to do;
* ``asleep``       - no runtime has it open.

Four more are of a session that changes files in a git worktree
(``tree_work.py``), which ``tree`` on its card tells of:

* ``landing``      - its commission is done, and what it changed is on its
  way into the project's directory (being checked, waiting for its turn,
  or being merged);
* ``resolving``    - that clashed, and it merges what clashed;
* ``held``         - it is done and waits for the user to say that it lands;
* ``unlanded``     - it was not landed, and the user decides what becomes of
  what it changed.

The first two stand in for ``working`` while its commission is under way,
the other two for ``idle`` or ``asleep`` once it has none in hand.

The state is the session's; how the commission in hand stands is said by
``commission.status``. So a session whose commission rests until a time it
set, or waits for its turn, is ``asleep`` with a commission whose status is
``resting`` or ``queued``: nobody is at it, and nobody has to do anything.

``agent_id`` names the task agent a session is one of (``ledger.Agent``),
None for a task agent another one started and for a copy. ``shelved`` says
that it takes no work until the user recalls it: ``idle`` for one whose last
commission was over long ago (a project is shown with the member last in
use, however long ago that was), ``dismissed`` for one the user dismissed
that is still at something filed in it before; empty otherwise. Those that
are shelved with nothing under way are in ``NekoPowerHost.library``.

``doing`` is put together from the ledger: the title of the commission in
hand, the item of its last todo list that is in progress, and the tool it
called last with what that was called on. Empty without a commission in
hand.

``read_team_tasks`` reads, for the same page, the task list a leader shares
with the members of a team it started (its ``tasks.json``), which no card
carries: a page asks for it when it shows that team.

``revision`` stands for everything on the board: two boards with the same
revision are the same. A page asks every couple of seconds with the
revision it has (``known_revision``) and is told ``{"revision", "unchanged":
True}`` while nothing changed. That costs one count read from the ledger and
the dates of the project and template files; only when one of those moved
is the board put together again, and its revision compared.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat as stat_module
import time
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePath
from typing import Any

from nekopower.host import _copy_trees
from nekopower.host.growth import standing
from nekopower.host.ledger import PROJECT_KINDS, TREE_WAITING_FOR_PR, BoardRows, Commission, Ledger, Session, Tree
from nekopower.host.paths import DEFAULT_PROJECT, SpacePaths
from nekopower.host.space import PROJECT_ARCHIVED, Project, TaskAgentSpace
from nekopower.host.templates import SHADOW, Listed, TemplateStore

logger = logging.getLogger(__name__)

STATES: tuple[str, ...] = (
    "working", "waiting_user", "idle", "asleep", "compacting",
    # Of a session that changes files in a git worktree (``tree`` on its card says which):
    # what it changed is on its way into the project's directory; it merges what clashed
    # there; it is done and waits for the user to say that it lands; it was not landed, and
    # the user decides what becomes of it.
    "landing", "resolving", "held", "unlanded",
)
# How a git worktree stands, by which the state of its session is told instead of by
# its commission: while that is under way, and once it is over.
_TREE_AT_WORK: frozenset[str] = frozenset({"landing", "resolving"})
_TREE_WAITS: frozenset[str] = frozenset({"held", "unlanded"})

# Tool calls that say nothing of what a session is at: its reports, and the
# todo list / task DAG writes, which are read for the item in progress instead.
_NOT_A_STEP: frozenset[str] = frozenset({"report", "todo_write", "task_create", "task_update"})
# What a tool was called on, by the argument that says so, the first that is there.
_OBJECT_KEYS: tuple[str, ...] = (
    "file_path", "path", "command", "pattern", "url", "query", "name", "description", "session", "agent",
    "subject", "task_id",
)
_PATH_KEYS: frozenset[str] = frozenset({"file_path", "path"})
# What a tool was called on that is not told to a model when what a session is doing is told
# to one (her query, ``TaskBrain.query``): a command, an address, words searched for or a
# pattern looked for may carry a password, a token or a signed address. The tool is named
# alone then. The HUD and the board, which stay on this machine, show them.
_NOT_FOR_A_MODEL: frozenset[str] = frozenset({"command", "url", "query", "pattern"})
_USAGE: tuple[str, ...] = ("requests", "tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write")


def state_of(session: Session, commission: Commission | None) -> str:
    """Return how a session stands, one of ``STATES``; see the module docstring."""
    if session.status == "compacting":
        return "compacting"
    if commission is not None and commission.status == "waiting_user":
        return "waiting_user"
    if commission is not None and commission.status == "working" and not commission.resting:
        return "working"
    if session.status == "running" and commission is None:
        # Its commission ended a moment ago and the session is not let go of yet.
        return "working"
    if session.status == "idle":
        return "idle"
    return "asleep"


def _cut(text: Any, max_tokens: int) -> str:
    from utils.tokenize import truncate_to_tokens

    return truncate_to_tokens(" ".join(str(text or "").split()), max_tokens)


def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    args = call.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return _read_cut(args)
    return args if isinstance(args, dict) else {}


_OUTER_CUT_KEYS: frozenset[str] = frozenset({"tool", "group"})
_ARG_CUT_KEYS: frozenset[str] = frozenset((*_OBJECT_KEYS, "status", "active_form"))
_ALL_CUT_KEYS: frozenset[str] = _OUTER_CUT_KEYS | _ARG_CUT_KEYS
_WS_RE = re.compile(r"\s*")
_WS_COMMA_RE = re.compile(r"[\s,]*")


def _scan_shallow_object(
    text: str,
    start: int,
    wanted_strings: frozenset[str],
    *,
    capture_todos: bool = False,
    capture_arguments_start: bool = False,
) -> tuple[dict[str, Any], int | None]:
    """Scan direct depth-1 fields of a possibly-truncated JSON object starting at ``start``."""
    decoder = json.JSONDecoder()
    pos = _WS_RE.match(text, start).end()
    if pos >= len(text) or text[pos] != "{":
        return {}, None
    pos += 1
    found: dict[str, Any] = {}
    arguments_start: int | None = None
    while pos < len(text):
        pos = _WS_COMMA_RE.match(text, pos).end()
        if pos >= len(text) or text[pos] == "}":
            break
        if text[pos] != '"':
            break
        try:
            key, pos = decoder.raw_decode(text, pos)
        except ValueError:
            break
        if not isinstance(key, str):
            break
        pos = _WS_RE.match(text, pos).end()
        if pos >= len(text) or text[pos] != ":":
            break
        pos = _WS_RE.match(text, pos + 1).end()
        if pos >= len(text):
            break
        if capture_arguments_start and key == "arguments" and text[pos] == "{":
            arguments_start = pos
            try:
                _val, pos = decoder.raw_decode(text, pos)
            except ValueError:
                break
            continue
        if capture_todos and key == "todos" and text[pos] == "[":
            items: list[Any] = []
            arr_pos = pos + 1
            while arr_pos < len(text):
                arr_pos = _WS_COMMA_RE.match(text, arr_pos).end()
                if arr_pos >= len(text) or text[arr_pos] == "]":
                    break
                try:
                    item, arr_pos = decoder.raw_decode(text, arr_pos)
                except ValueError:
                    arr_pos = len(text)
                    break
                items.append(item)
            found["todos"] = items
            if arr_pos < len(text) and text[arr_pos] == "]":
                pos = arr_pos + 1
                continue
            break
        if key in wanted_strings and text[pos] == '"':
            try:
                value, pos = decoder.raw_decode(text, pos)
            except ValueError:
                break
            found[key] = value
            continue
        try:
            _ignored, pos = decoder.raw_decode(text, pos)
        except ValueError:
            break
    return found, arguments_start


def _read_cut(text: str) -> dict[str, Any]:
    """Return what can still be read of tool arguments that were cut off where they were stored.

    Arguments longer than an event row holds are kept as the beginning of
    their JSON text (``TaskAgentManager._compact``): a file written whole,
    a long passage replaced, a long todo list. That is no JSON any more,
    and it is just then that the user wants to see which file it is. The
    short fields that say what a tool was called on usually stand at the
    beginning, whole: each is read by its name at its own JSON nesting
    level so nested objects (such as ``metadata.status``) cannot shadow
    direct ``arguments`` fields. Of a todo list, the items that are whole.
    """
    outer, arguments_start = _scan_shallow_object(
        text,
        0,
        _ALL_CUT_KEYS,
        capture_todos=True,
        capture_arguments_start=True,
    )
    if arguments_start is not None:
        inner, _ = _scan_shallow_object(
            text,
            arguments_start,
            _ARG_CUT_KEYS,
            capture_todos=True,
            capture_arguments_start=False,
        )
        result: dict[str, Any] = {k: outer[k] for k in _OUTER_CUT_KEYS if k in outer}
        result["arguments"] = inner
        return result
    return outer


def _unwrap_call(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return ``(effective_tool_name, effective_args)``, unwrapping ``more_tools`` when it invokes a tool."""
    name = str(call.get("tool_name") or "")
    args = _arguments(call)
    if name == "more_tools":
        reached = args.get("tool")
        if isinstance(reached, str) and reached.strip():
            if "arguments" in args:
                given = args.get("arguments")
                return reached.strip(), (given if isinstance(given, dict) else {})
            # Truncated ``more_tools`` JSON recovered by ``_read_cut`` carries flat keys.
            return reached.strip(), {k: v for k, v in args.items() if k != "tool"}
    return name, args


def _step(call: dict[str, Any], *, for_a_model: bool = False) -> str:
    """Return a tool call in a few words: the tool, and what it was called on when its arguments say.

    ``for_a_model``: what it was called on is left out where that may carry
    a secret (``_NOT_FOR_A_MODEL``).
    """
    name, args = _unwrap_call(call)
    if name == "more_tools" and isinstance(args.get("group"), str) and args["group"].strip():
        return f"{name}: {args['group'].strip()}"
    for key in _OBJECT_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            if for_a_model and key in _NOT_FOR_A_MODEL:
                return name
            if for_a_model:
                # An address may stand where a path does: what follows its "?" (a signature,
                # a token) is not told to a model.
                value = value.split("?", 1)[0]
                if not value.strip():
                    return name
            if key in _PATH_KEYS:
                # The end of a path says which file; its beginning is the same for all.
                value = "/".join(PurePath(value.replace("\\", "/")).parts[-2:])
            return f"{name}: {' '.join(value.split())}"
    return name


def _active_progress(calls: tuple[dict[str, Any], ...]) -> str | None:
    """Return the active display phrase from the latest ``todo_write`` or task DAG update."""
    ended_tasks: set[str] = set()
    # Track active_form and subject separately so an explicit ``active_form=""``
    # clears any older active_form and falls back to subject.
    latest_active_form: dict[str, str] = {}
    latest_subject: dict[str, str] = {}
    pending_task_id: str | None = None
    pending_needs_subject_only = False
    todos_seen = False
    for call in calls:
        name, args = _unwrap_call(call)
        if name == "todo_write":
            if call.get("_is_error"):
                continue
            if not todos_seen and pending_task_id is None:
                todos_seen = True
                listed = args.get("todos")
                for item in listed if isinstance(listed, list) else []:
                    if isinstance(item, dict) and item.get("status") == "in_progress":
                        label = str(item.get("active_form") or "").strip() or str(item.get("content") or "").strip()
                        if label:
                            return label
            continue
        if name == "task_update":
            if call.get("_is_error") or call.get("_settled") is False:
                continue
            tid = str(args.get("task_id") or "").strip()
            status = str(args.get("status") or "").strip()
            has_active_form = "active_form" in args
            raw_active = str(args.get("active_form") or "").strip() if has_active_form else ""
            raw_subject = str(args.get("subject") or "").strip()
            if tid:
                if has_active_form and tid not in latest_active_form:
                    latest_active_form[tid] = raw_active
                if raw_subject and tid not in latest_subject:
                    latest_subject[tid] = raw_subject
            if pending_task_id is not None:
                if tid == pending_task_id:
                    if pending_needs_subject_only:
                        if raw_subject:
                            return raw_subject
                    else:
                        if has_active_form:
                            if raw_active:
                                return raw_active
                            if raw_subject:
                                return raw_subject
                            pending_needs_subject_only = True
                        elif raw_subject:
                            return raw_subject
                continue
            if status in ("completed", "deleted", "pending") and tid:
                ended_tasks.add(tid)
                continue
            if status == "in_progress" and tid not in ended_tasks:
                if tid and tid in latest_active_form:
                    if latest_active_form[tid]:
                        return latest_active_form[tid]
                    if latest_subject.get(tid):
                        return latest_subject[tid]
                    pending_task_id = tid
                    pending_needs_subject_only = True
                    continue
                resolved = raw_active or (latest_subject.get(tid) if tid else "") or raw_subject
                if resolved:
                    return resolved
                if tid:
                    pending_task_id = tid
                    pending_needs_subject_only = has_active_form and not raw_active
                continue
    if pending_task_id is not None:
        return f"task #{pending_task_id}"
    return None


def doing_of(commission: Commission | None, calls: tuple[dict[str, Any], ...], *, for_a_model: bool = False) -> str:
    """Return what a session is doing right now, in one line; empty without a commission in hand.

    ``calls`` are the latest tool calls of the commission, the newest
    first, as the ledger has them. ``for_a_model``: to be told to a model,
    so the last call is told without what may carry a secret (``_step``).
    """
    from config.nekopower_settings import BOARD_DOING_MAX_TOKENS, BOARD_DOING_PART_MAX_TOKENS

    if commission is None:
        return ""
    parts = [_cut(commission.title, BOARD_DOING_PART_MAX_TOKENS)]
    active = _active_progress(calls)
    if active:
        parts.append(_cut(active, BOARD_DOING_PART_MAX_TOKENS))
    # (A call that names no tool is no step either: the one before it is the last.)
    last = next(
        (call for call in calls if (name := _unwrap_call(call)[0]) and name not in _NOT_A_STEP), None
    )
    if last is not None:
        parts.append(_cut(_step(last, for_a_model=for_a_model), BOARD_DOING_PART_MAX_TOKENS))
    return _cut(" · ".join(part for part in parts if part), BOARD_DOING_MAX_TOKENS)


def _commission_of(commission: Commission | None) -> dict[str, Any] | None:
    if commission is None:
        return None
    return {
        "id": commission.id,
        "title": commission.title,
        "status": "resting" if commission.resting else commission.status,
        "started_at": commission.started_at,
        # What it asks, while it waits for the user: a question about a
        # permission as the gate put it (its category, what exactly, the
        # answers on offer), any other in the words it was asked in.
        "ask": commission.question() if commission.status == "waiting_user" else None,
    }


def card_of(
    session: Session,
    commission: Commission | None,
    calls: tuple[dict[str, Any], ...],
    template: Listed | None,
    model: str | None,
    tree: Tree | None = None,
    team: str | None = None,
    shelved: str = "",
    level: dict[str, int] | None = None,
    tree_kind: str | None = None,
) -> dict[str, Any]:
    """Return the card of one session.

    ``tree`` is the git worktree to show with it (``tree_of``); ``team``
    what its team is told by, for a leader that started one and for the
    task agents of it; ``shelved`` how its task agent stands as one that
    takes work (``ledger.SHELVED``); ``level`` how far its task agent has
    come (``growth.standing``), None for a session that is no task agent's.
    """
    found = template.template if template is not None else None
    state = state_of(session, commission)
    if tree is not None:
        if tree.state in _TREE_AT_WORK and state == "working" and commission is not None and tree.commission_id == commission.id:
            # (One that waits for the user's answer meanwhile shows as waiting.)
            state = tree.state
        elif tree.state in _TREE_WAITS and commission is None and state in ("idle", "asleep"):
            # (A session that is being summed up shows as that.)
            state = tree.state
    return {
        "id": session.id,
        # The task agent it is a session of, and whether that takes no work until the user
        # recalls it (``idle``, ``dismissed``; empty for one that takes work).
        "agent_id": session.agent_id,
        "shelved": shelved,
        "level": level,
        "name": session.name,
        "kind": session.kind,
        "lanlan_name": session.lanlan_name,
        "runtime": session.runtime,
        "workdir": session.workdir,
        "preset": session.preset,
        # The preset its task agent was last started under, where that is another than the one
        # it has (``Session.preset_told``): the change holds from its next start.
        "preset_was": session.preset_told if session.preset_told and session.preset_told != session.preset else None,
        # A copy is drawn as a copy; a preset whose template cannot be used, plainly.
        "avatar": SHADOW if session.preset == SHADOW else (found.avatar if found is not None else "general"),
        "label": found.label if found is not None else "",
        "description": found.description if found is not None else "",
        "title": session.title,
        "title_by": session.title_by,
        "duty": session.duty,
        "duty_by": session.duty_by,
        "summary": session.summary,
        "summary_by": session.summary_by,
        "doing": doing_of(commission, calls),
        "state": state,
        "leader": session.kind == "project",
        # Who started it, or of which session it is a copy.
        "parent": session.parent_id or session.forked_from,
        # The same for a leader and the task agents it started for the commission
        # it is at (the id of that commission); None for a session of no team.
        "team": team,
        # The name of the model it is sent to and nothing else of it: never
        # its address or key. Its own, as it was settled (``role_models.py``);
        # the task agent model's for one that was not settled yet.
        "model": session.model_name or model,
        # Why the model set for its preset could not be used, and its
        # preset's default was (one of ``role_models.FALLBACK_REASONS``);
        # None when it could.
        "model_fallback": session.model_fallback or None,
        # The slot of the model panel the user set this one task agent to be sent to
        # (``Ledger.set_model``); None for one that goes by its preset.
        "model_set": session.model_set or None,
        "usage": {**{name: getattr(session, name) for name in _USAGE}, "tokens": session.tokens},
        "context_tokens": session.context_tokens,
        "last_active_at": session.last_active_at,
        # The git worktree it changes files in, or left for the user to decide on:
        # where it is, how it stands (``ledger.TREE_STATES``), how often it was sent
        # back to merge (``rounds``) or with what an inspector found (``checks``), the
        # files that clashed last, why it was not landed (``tree_work.TREE_REASONS``),
        # and the commission it was made for. None for a session with none.
        "tree": (
            {
                "id": tree.id, "path": tree.path, "workdir": tree.workdir, "state": tree.state,
                "kind": tree_kind or "git",
                "rounds": tree.rounds, "checks": tree.checks, "conflicts": list(tree.conflicts),
                "reason": tree.reason, "project_dir": tree.project_dir, "commission_id": tree.commission_id,
                **tree.pr_details(),
            }
            if tree is not None
            else None
        ),
        "commission": _commission_of(commission),
    }


def tree_of(trees: list[Tree], commission: Commission | None) -> Tree | None:
    """Return the git worktree a session's card shows, of those on record for the session; None for none.

    The one its commission in hand is worked on in (before one of that
    commission the user sees to personally); else the oldest that
    waits for the user (held back, or not landed); else one the user
    sees to personally. Never one the user discarded, which is only
    waiting to be removed.
    """
    trees = [tree for tree in trees if tree.state != "discarding"]
    if commission is not None:
        mine = [tree for tree in trees if tree.commission_id == commission.id]
        for tree in sorted(mine, key=lambda tree: tree.state == "kept"):
            return tree
    for wanted in (_TREE_WAITS, frozenset({TREE_WAITING_FOR_PR}), frozenset({"kept"})):
        for tree in trees:
            if tree.state in wanted:
                return tree
    return None


# What the host keeps on a task of a team's list about the member whose part it is (``team_board.py``):
# the commission of that member. The only key of a task's metadata a page is given, and only as a string
# this long at most (an id). How that part stands is read from the ledger (``member_states``), never
# from the file.
TEAM_TASK_METADATA_KEYS: tuple[str, ...] = ("team_member",)
_TEAM_TASK_METADATA_MAX_CHARS = 128


def member_state(status: str, trees: list[tuple[str, str]], landed: bool) -> tuple[str, str | None]:
    """Return how a member's part of a team stands, and why it was not merged where it was not.

    ``status`` is its commission's; ``trees`` the ``(state, reason)`` of each
    git worktree made for that commission, the oldest first; ``landed``
    whether what it changed was merged (a ``landed`` event). One of
    ``working`` / ``handed_back`` (done, and what it changed being checked
    or merged: a worktree of it is ``landing``) / ``landed`` / ``done`` (it
    changed nothing to merge) / ``not_landed`` (with why: the reason of the
    worktree left for the user) / ``blocked`` / ``failed`` / ``stopped``.
    """
    if status == "done":
        # Merged but for files that are never carried over (too large, or a repository of their own):
        # those wait in its worktree, and the part is not all in the project.
        if any(state in ("unlanded", "kept") and reason == "skipped" for state, reason in trees):
            return "not_landed", "skipped"
        return ("landed" if landed else "done"), None
    if status == "cancelled":
        return "stopped", None
    if status == "failed":
        return "failed", None
    if status == "blocked":
        # Stuck by its landing: what it changed waits in its worktree for the user. A worktree kept
        # as ``stopped`` was kept after the commission ended otherwise: it is stuck by its own word.
        kept = [reason for state, reason in trees if state in ("unlanded", "held") and reason != "stopped"]
        if kept:
            return "not_landed", kept[-1] or None
        return "blocked", None
    if status == "working" and any(state == "landing" for state, _reason in trees):
        return "handed_back", None
    return "working", None


def member_states(conn: sqlite3.Connection, commission_ids: list[str]) -> dict[str, tuple[str, str | None]]:
    """Return how the members of a team stand, by their commissions; see ``member_state``. On the ledger's thread.

    Three reads for all of them together, whatever their number: their
    commissions, the worktrees made for those, and which were merged. A
    commission that is not on record is not in the answer.
    """
    wanted = sorted({item for item in commission_ids if item})
    if not wanted:
        return {}
    marks = ", ".join("?" for _ in wanted)
    statuses = {
        str(row[0]): str(row[1]) for row in conn.execute(f"SELECT id, status FROM commissions WHERE id IN ({marks})", wanted)
    }
    trees: dict[str, list[tuple[str, str]]] = {}
    for commission_id, state, reason in conn.execute(
        f"SELECT commission_id, state, reason FROM worktrees WHERE commission_id IN ({marks}) ORDER BY created_at, rowid",
        wanted,
    ):
        trees.setdefault(str(commission_id), []).append((str(state), str(reason or "")))
    landed = {
        str(row[0])
        for row in conn.execute(
            f"SELECT DISTINCT commission_id FROM events WHERE type = 'landed' AND commission_id IN ({marks})", wanted
        )
    }
    return {
        commission_id: member_state(status, trees.get(commission_id, []), commission_id in landed)
        for commission_id, status in statuses.items()
    }


def read_team_tasks(path: Path, known_revision: str | None = None, mark: str = "") -> dict[str, Any]:
    """Return the task list a leader shares with its team, as the file ``path`` has it now. Blocking.

    ``path`` is the ``tasks.json`` in the leader's session directory, which
    the leader and the members of its team write through their task tools
    (``nekopower/runtime/tools/tasks.py``). It is read here for a page that
    shows it, and nothing else: no lock is taken (the file is only ever
    replaced whole), no model and no runtime is asked, and nothing is
    written.

    ``{"tasks": [...], "more": int, "updated_at": float | None, "revision": str | None}``, each
    task ``{"id", "subject", "status", "owner", "blocked_by", "blocks",
    "description", "description_cut", "metadata"}`` in the order of their
    ids. Of the metadata only what the host keeps of a team's member there
    is given (``TEAM_TASK_METADATA_KEYS``: whose part it is, a short
    string); nothing else of it. How that part stands is not read here
    (``member_states``, ``NekoPowerHost.team_tasks``). At most
    ``TEAM_TASKS_MAX_ROWS`` are given, ``more`` counting those left out.
    The subject and the description are cut to ``TEAM_TASKS_SUBJECT_MAX_TOKENS``
    and ``TEAM_TASKS_DESCRIPTION_MAX_TOKENS``; ``description_cut`` says the
    description was. ``updated_at`` is when the file was last written.

    ``revision`` stands for the file as it was read (which file it is,
    when it was last written, and how large it is), and for ``mark``,
    what else the answer is put together from (the ledger, for how each
    part stands). A page that shows the list asks again
    every few seconds with the revision it has (``known_revision``) and is
    told ``{"revision", "unchanged": True}`` while the file is the same:
    nothing of it is read or put together again then.

    A list that is not there, cannot be read, is not one (not JSON, not
    the shape the task tools write, a dependency cycle), is a symbolic link
    or is larger than ``TEAM_TASKS_FILE_MAX_BYTES`` comes back with no
    tasks, quietly: the page shows an empty list, not an error.
    """
    from config import nekopower_settings as settings
    from nekopower.runtime.tools.tasks import TaskDagState
    from utils.tokenize import truncate_to_tokens

    nothing: dict[str, Any] = {"tasks": [], "more": 0, "updated_at": None, "revision": None}
    most_bytes = int(settings.TEAM_TASKS_FILE_MAX_BYTES)
    try:
        # What is checked is what is read: the file is opened once, and it is the same regular
        # file that was looked at without following a link (the tools replace it whole). Where
        # the system has them, a link put in its place since is not followed at all, and a pipe
        # put there does not hold the opening up; elsewhere, what was opened is told apart from
        # what was looked at.
        seen = os.lstat(path)
        if not stat_module.S_ISREG(seen.st_mode):
            return nothing
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            stat = os.fstat(descriptor)
            if (stat.st_dev, stat.st_ino) != (seen.st_dev, seen.st_ino) or not stat_module.S_ISREG(stat.st_mode):
                return nothing
            if stat.st_size > most_bytes:
                return nothing
            # The file is replaced whole on each write: which file it is tells a write apart where the time and the size do not.
            revision = f"{stat.st_dev}.{stat.st_ino}.{stat.st_mtime_ns}.{stat.st_size}" + (f"|{mark}" if mark else "")
            if known_revision is not None and known_revision == revision:
                return {"revision": revision, "unchanged": True}
            chunks: list[bytes] = []
            left = most_bytes + 1
            while left > 0:
                chunk = os.read(descriptor, min(left, 1 << 20))
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
        finally:
            os.close(descriptor)
        data = b"".join(chunks)
        if len(data) > most_bytes:
            return nothing
        raw = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return nothing
    if not raw.strip():
        return {**nothing, "updated_at": stat.st_mtime, "revision": revision}
    try:
        state = TaskDagState.from_json(json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        return nothing
    listed = state.to_json()["tasks"]
    most = max(0, int(settings.TEAM_TASKS_MAX_ROWS))
    tasks: list[dict[str, Any]] = []
    for item in listed[:most]:
        description = str(item.get("description") or "")
        shown = truncate_to_tokens(description, settings.TEAM_TASKS_DESCRIPTION_MAX_TOKENS)
        kept = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        metadata = {
            key: kept[key]
            for key in TEAM_TASK_METADATA_KEYS
            if isinstance(kept.get(key), str) and 0 < len(kept[key]) <= _TEAM_TASK_METADATA_MAX_CHARS
        }
        tasks.append(
            {
                "id": item["id"],
                "subject": truncate_to_tokens(str(item.get("subject") or ""), settings.TEAM_TASKS_SUBJECT_MAX_TOKENS),
                "status": item["status"],
                "owner": item["owner"],
                "blocked_by": list(item["blocked_by"]),
                "blocks": list(item["blocks"]),
                "description": shown,
                "description_cut": shown != description,
                "metadata": metadata,
            }
        )
    return {"tasks": tasks, "more": max(0, len(listed) - most), "updated_at": stat.st_mtime, "revision": revision}


def _day_start(now: float) -> float:
    """Return when the day ``now`` is in began, by the clock of this computer."""
    day = time.localtime(now)
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))


class Board:
    """Puts the board together and says whether it changed; see the module docstring.

    ``model`` returns the name of the task agent model of the main app, or
    None: shown for a session whose own was not settled yet.
    """

    def __init__(
        self,
        *,
        ledger: Ledger,
        space: TaskAgentSpace,
        templates: TemplateStore,
        paths: Callable[[], SpacePaths],
        model: Callable[[], Awaitable[str | None]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ledger = ledger
        self._space = space
        self._templates = templates
        self._paths = paths
        self._model = model
        self._clock = clock
        # By what was asked for (project, character): the marks the board
        # was last put together at, when, and the revision it had.
        self._kept: dict[tuple[str | None, str | None], tuple[Any, float, str]] = {}

    def _files_mark(self) -> tuple[Any, ...]:
        """Return what changes when a project's record or a template file does. Blocking.

        The names of the project directories with the date and size of
        each one's record, and the template files of the space and of
        each project (``TemplateStore.signature``).
        """
        paths = self._paths()
        marks: list[Any] = [self._templates.signature(None)]
        try:
            directories = sorted(item for item in paths.projects_dir().iterdir() if item.is_dir())
        except OSError:
            directories = []
        for directory in directories:
            try:
                stat = (directory / SpacePaths.PROJECT_FILE).stat()
                record: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                record = None
            marks.append((directory.name, record, self._templates.project_signature(directory.name)))
        return tuple(marks)

    async def _mark(self) -> tuple[Any, ...]:
        """Return the cheap marks of a change: the ledger's count of writes, and the dates of the files."""
        return (self._ledger.instance, await self._ledger.changes(), await asyncio.to_thread(self._files_mark))

    async def view(
        self, project: str | None = None, lanlan_name: str | None = None, known_revision: str | None = None,
        *, outside: bool = True,
    ) -> dict[str, Any]:
        """Return the board, or ``{"revision", "unchanged": True}`` when it is as ``known_revision`` had it."""
        from config.nekopower_settings import BOARD_REVISION_KEPT_SECONDS

        key = (project, lanlan_name, outside)
        now = self._clock()
        mark = await self._mark()
        kept = self._kept.get(key)
        if (
            kept is not None
            and kept[0] == mark
            and 0 <= now - kept[1] < BOARD_REVISION_KEPT_SECONDS
            and kept[2] == known_revision
        ):
            return {"revision": known_revision, "unchanged": True}
        board, whole = await self._build(project, lanlan_name, now, outside)
        revision = hashlib.sha256(
            json.dumps(board, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        if whole:
            # The marks as they were read before the board was: a write that
            # came in between shows as a change the next time, and costs one
            # more look, not a board that is taken to be unchanged.
            self._kept[key] = (mark, now, revision)
        else:
            # Something of it could not be read (the projects, the model, the
            # templates) and it is shown without: put together again the next
            # time, whatever the marks say, so what was missing is there as
            # soon as it can be read.
            self._kept.pop(key, None)
        if known_revision is not None and known_revision == revision:
            return {"revision": revision, "unchanged": True}
        return {"revision": revision, **board}

    async def _projects(self) -> tuple[list[Project], set[str]] | None:
        """Return the projects on the board, and the names of the archived ones that are left off it; None when they cannot be read."""
        from config.nekopower_settings import BOARD_ARCHIVED_PROJECTS_MAX

        try:
            found = await self._space.list_projects(include_archived=True)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the sessions are shown all the same, under the names they have
            logger.warning("listing the projects for the board failed", exc_info=True)
            return None
        active = [item for item in found if item.status != PROJECT_ARCHIVED and item.name != DEFAULT_PROJECT]
        in_use = {item.name for item in active}
        # Of a name archived more than once, and of one in use again, the latest stands for it.
        archived: list[Project] = []
        for item in sorted(
            (item for item in found if item.status == PROJECT_ARCHIVED),
            key=lambda item: item.archived_at or 0.0,
            reverse=True,
        ):
            if item.name not in in_use and item.name not in {other.name for other in archived}:
                archived.append(item)
        left_off = {item.name for item in archived[BOARD_ARCHIVED_PROJECTS_MAX:]}
        return [*active, *archived[:BOARD_ARCHIVED_PROJECTS_MAX]], left_off

    async def _build(
        self, project: str | None, lanlan_name: str | None, now: float, outside: bool
    ) -> tuple[dict[str, Any], bool]:
        """Return the board, and whether all of it could be read."""
        from config import nekopower_settings as settings

        rows: BoardRows = await self._ledger.board_rows(
            lanlan_name=lanlan_name,
            project=project,
            recent_since=now - settings.BOARD_RECENT_SECONDS,
            child_since=now - settings.BOARD_CHILD_RECENT_SECONDS,
            day_start=_day_start(now),
            loose_max=settings.BOARD_LOOSE_MAX,
            children_max=settings.BOARD_CHILDREN_MAX,
            events_each=settings.BOARD_DOING_EVENTS,
            outside=outside,
        )
        whole = True
        read = await self._projects()
        if read is None:
            whole, read = False, ([], set())
        found, left_off = read
        projects = [item for item in found if project is None or item.name == project]
        try:
            model = await self._model()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the board is shown without it
            logger.warning("reading the model of the task agents for the board failed", exc_info=True)
            whole, model = False, None

        by_id = {session.id: session for session in rows.sessions}

        def lead_of(session: Session) -> Session:
            # The session a task agent or a copy is shown under: its starter,
            # or the session it is a copy of. (Only those of the sessions on
            # the board are read, so that one is among them.)
            return by_id.get(session.parent_id or session.forked_from or "", session)

        # Which templates each session's project goes by, read once a project.
        wanted = {
            session.project if session.project != DEFAULT_PROJECT else None
            for session in (*rows.sessions, *rows.channel_sessions)
        }

        def listings() -> dict[str | None, dict[str, Listed]]:
            return {name: {item.name: item for item in self._templates.listing(name)} for name in wanted}

        try:
            templates = await asyncio.to_thread(listings)
        except Exception:  # noqa: BLE001 - the cards are shown without what their templates say
            logger.warning("reading the templates for the board failed", exc_info=True)
            whole, templates = False, {}

        # The git worktrees (or non-git directory copies) on record, by the session each was made for.
        trees: dict[str, list[Tree]] = {}
        tree_paths: dict[str, str] = {}
        try:
            for tree in await self._ledger.trees():
                if tree.session_id:
                    trees.setdefault(tree.session_id, []).append(tree)
                    if tree.path:
                        tree_paths[tree.id] = tree.path
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the cards are shown without them
            logger.warning("reading the git worktrees for the board failed", exc_info=True)
            whole = False

        def _classify_tree_kinds() -> dict[str, str]:
            kinds: dict[str, str] = {}
            for tid, raw_path in tree_paths.items():
                path = Path(raw_path)
                try:
                    is_copy = (
                        _copy_trees.copy_meta_dir(path).exists()
                        or _copy_trees.read_copy_meta(path, strict=True) is not None
                    )
                    kinds[tid] = "copy" if is_copy else "git"
                except (OSError, ValueError):
                    kinds[tid] = "copy"
            return kinds

        tree_kinds = await asyncio.to_thread(_classify_tree_kinds) if tree_paths else {}
        # Leaders that have task agents they started on the board: a team, told by the
        # commission the leader is at (by the leader itself while it is at none).
        teams = {
            by_id[session.parent_id].id: (rows.in_hand[session.parent_id].id if session.parent_id in rows.in_hand else session.parent_id)
            for session in rows.sessions
            if session.kind == "child" and session.parent_id in by_id and by_id[session.parent_id].kind == "project"
        }

        lifetime = settings.SESSION_SINGLE_LIFETIME_DAYS * 86400.0

        def shelved(session: Session) -> str:
            agent = rows.agents.get(session.agent_id or "")
            if agent is None:
                return ""
            # With something under way in it, it is at that, however long it was out of use
            # before (``Ledger.session_alive``). One the user dismissed is dismissed all the
            # same, and takes nothing more once this is over: nobody is offered to dismiss it
            # a second time.
            return agent.shelved(session, now, float("inf") if session.id in rows.in_hand else lifetime)

        def card(session: Session) -> dict[str, Any]:
            commission = rows.in_hand.get(session.id)
            scope = session.project if session.project != DEFAULT_PROJECT else None
            chosen_tree = tree_of(trees.get(session.id, []), commission)
            return card_of(
                session,
                commission,
                rows.tool_calls.get(commission.id, ()) if commission is not None else (),
                templates.get(scope, {}).get(session.preset),
                model,
                tree=chosen_tree,
                tree_kind=tree_kinds.get(chosen_tree.id) if chosen_tree is not None else None,
                team=teams.get(session.id) or (teams.get(session.parent_id or "") if session.kind == "child" else None),
                shelved=shelved(session),
                level=standing(rows.done[session.agent_id]) if session.agent_id in rows.done else None,
            )

        # Every lead with what is shown under it, in the order they were read.
        under: dict[str, list[Session]] = {}
        for session in rows.sessions:
            if session.kind in ("child", "fork"):
                under.setdefault(lead_of(session).id, []).append(session)

        def cards(leads: list[Session], most: int) -> list[dict[str, Any]]:
            # Every lead has its place before what is shown under any of
            # them: a second lead is not crowded out by the first one's task
            # agents. Each still stands in front of its own.
            room = max(most - len(leads), 0)
            members: list[dict[str, Any]] = []
            for lead in leads:
                members.append(card(lead))
                shown = under.get(lead.id, [])[:room]
                room -= len(shown)
                members.extend(card(item) for item in shown)
            return members[:most]

        leads_of: dict[str, list[Session]] = {}
        loose: list[Session] = []
        for session in rows.sessions:
            if session.kind in PROJECT_KINDS and session.project:
                # The leader of a project, if it has one, and its members.
                leads_of.setdefault(session.project, []).append(session)
            elif session.kind in ("single", "outside"):
                loose.append(session)
        known = {item.name for item in projects}
        listed = [
            {
                "name": item.name,
                "description": item.description,
                "description_by": item.description_by,
                "workdir": item.workdir,
                "archived": item.status == PROJECT_ARCHIVED,
                "done_today": rows.done_today.get(item.name, 0),
                "members": cards(leads_of.get(item.name, []), settings.BOARD_MEMBERS_MAX),
            }
            for item in projects
        ]
        # A session whose project has no record that could be read is shown
        # under the name it has: it is at work all the same.
        for name, leads in leads_of.items():
            if name in known or name in left_off or (project is not None and name != project):
                continue
            listed.append(
                {
                    "name": name,
                    "description": "",
                    "description_by": "",
                    "workdir": leads[0].workdir,
                    "archived": False,
                    "done_today": rows.done_today.get(name, 0),
                    "members": cards(leads, settings.BOARD_MEMBERS_MAX),
                }
            )
        channel_by_id = {session.id: session for session in rows.channel_sessions}
        channels = [
            {
                "id": binding.id,
                "lanlan_name": binding.lanlan_name,
                "channel_kind": binding.channel_kind,
                "session_key": binding.session_key,
                "session_id": binding.session_id,
                "runtime_set": binding.runtime_set,
                "memory_policy": binding.memory_policy(),
                "created_at": binding.created_at,
                "updated_at": binding.updated_at,
                "card": card(channel_by_id[binding.session_id]),
            }
            for binding in rows.channel_bindings
            if binding.session_id in channel_by_id and not shelved(channel_by_id[binding.session_id])
        ]
        result: dict[str, Any] = {"projects": listed, "loose": cards(loose, settings.BOARD_LOOSE_CARDS_MAX)}
        if channels:
            result["channels"] = channels
        return result, whole
