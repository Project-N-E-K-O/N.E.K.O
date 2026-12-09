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

"""The parts of a leader's team on the task board it shares with them (``start_team``), kept by the host.

When a leader starts a team, the host puts every part that was started
on the board the leader shares with its members (``tasks.json`` in the
leader's session directory, ``tree_work._cb_start_team``): the part's one
line as the subject, the member as the owner, the brief the member was
handed as the description, in progress. Each member is shown the open
entries of that board with its requests, so each knows which part the
others are on and who to leave what to; ``task_get`` reads a brief in full.
A part that was not started is not put on it: nobody is at it, and the
leader is told so in what ``start_team`` answers.

The board says two things of a part and no more: that it was given to
the member (in progress), and that the member's commission is done
(completed, ``mark_done``). A member that is at work, whose changes are
checked or wait for the user, that was stopped, failed or gave up, stays
in progress: its commission is not done. How it stands beyond that is the
ledger's to say (its commission and its worktree), and is read from there
by whoever shows it; nothing of it is copied here.

The one key the host writes in an entry's metadata is ``team_member``
(``TEAM_MEMBER_KEY``): the member's commission id. It tells which entry is
whose, and marks the entry as one the host keeps: no session is reminded
to keep it current.

An entry the leader made for a part itself before it started the team is
taken over rather than made twice (``_made_already``). One that is gone
from the board (the leader deleted it) is not made again.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from nekopower.runtime.tools.base import ToolError
from nekopower.runtime.tools.tasks import TEAM_MEMBER_KEY, TaskDagStore, TaskItem, _task_sort_key

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Part:
    """One part of a team that was started: who is at it, and what it was handed.

    ``subject`` is the part's line as the leader gave it, whole: an entry
    the leader made for it is told by that, and one made for it is titled
    by it within ``TEAM_BOARD_SUBJECT_MAX_TOKENS``.
    """

    name: str
    commission_id: str
    subject: str
    description: str


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _made_already(tasks: Mapping[str, TaskItem], part: Part) -> TaskItem | None:
    """Return the entry a leader made for a part itself before it started the team, or None.

    Among entries not completed and kept for no member yet: the first whose
    subject is the part's line (whitespace and case aside) and that has no
    owner or the member's name; else the only one owned by the member's
    name, whatever it says. More than one owned by it and none by that
    line: the leader split the part up itself, and the part gets an entry
    of its own beside them.
    """
    free = [
        tasks[tid]
        for tid in sorted(tasks, key=_task_sort_key)
        if tasks[tid].status != "completed" and TEAM_MEMBER_KEY not in tasks[tid].metadata
    ]
    line = _plain(part.subject)
    for item in free:
        if item.owner in ("", part.name) and _plain(item.subject) == line:
            return item
    owned = [item for item in free if item.owner == part.name]
    return owned[0] if len(owned) == 1 else None


def put_on_board(path: Path, parts: Sequence[Part]) -> dict[str, str]:
    """Put the parts of a team on the board at ``path``, each in progress and owned by its member. Blocking.

    Returns the entry of each part by the member's commission id. A part
    that cannot be put on it (the board is full or unreadable) is logged
    and left off: the team works all the same.
    """
    from config.nekopower_settings import TEAM_BOARD_SUBJECT_MAX_TOKENS
    from utils.tokenize import truncate_to_tokens_at_boundary

    store = TaskDagStore(path, shared=True)
    entries: dict[str, str] = {}
    for part in parts:
        kept = {TEAM_MEMBER_KEY: part.commission_id}
        try:
            store.load()
            earlier = _made_already(store.snapshot().tasks, part)
            item = None
            if earlier is not None:
                try:
                    # The leader's words stay: its subject, and its description where it wrote one. As
                    # the member (``actor``): one that another member took meanwhile is not taken from it.
                    item, _unblocked = store.update(
                        task_id=earlier.id, status="in_progress", owner=part.name, metadata=kept,
                        description=None if earlier.description.strip() else part.description, actor=part.name,
                    )
                except ToolError:
                    # Deleted or taken by another meanwhile: the part gets an entry of its own.
                    item = None
            if item is None:
                item = store.create(
                    subject=truncate_to_tokens_at_boundary(part.subject, TEAM_BOARD_SUBJECT_MAX_TOKENS),
                    description=part.description, owner=part.name, metadata=kept, status="in_progress",
                )
        except Exception:  # noqa: BLE001 - the board is for being seen; the team goes on without it
            logger.warning("putting part %r of a team on its board %s failed", part.name, path, exc_info=True)
            continue
        entries[part.commission_id] = item.id
    return entries


def mark_done(path: Path, commission_id: str) -> bool:
    """Mark the entry kept for a member on the board at ``path`` completed, its commission being done. Blocking.

    False when there is no such entry (it was never put on it, or the
    leader deleted it) or it is completed already: nothing is written
    then, and nobody is shown the board anew.
    """
    store = TaskDagStore(path, shared=True)
    store.load()
    item = next(
        (task for task in store.snapshot().tasks.values() if task.metadata.get(TEAM_MEMBER_KEY) == commission_id),
        None,
    )
    if item is None or item.status == "completed":
        return False
    try:
        store.update(task_id=item.id, status="completed")
    except ToolError:
        # Deleted meanwhile: there is none now.
        return False
    return True
