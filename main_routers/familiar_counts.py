# -*- coding: utf-8 -*-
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

"""How many task agents are at work and how many wait for the user, counted as the NekoPower console counts them.

The quick panel of the main page says "3 busy" or "1 waiting for you" beside
the master switch; the console says the same beside the title of its page of
task agents. Both must count alike, so this follows the console's own code,
which is the one that decides:

* how a card stands: ``familiarLook``
  (``frontend/plugin-manager/src/components/power/powerFormat.ts``) and
  ``MOODS`` (``.../power/colony/members.ts``);
* who is counted, and that a question NekoPower itself asks of a project
  (whether another task agent is to be opened, whether it gets a leader)
  waits for the user as well: ``status`` in ``.../power/colony/FamiliarColony.vue``
  and ``.../power/colony/useBesideAsks.ts``.

``tests/unit/test_familiar_counts.py`` reads the tables out of those files
and fails when the two part ways. Pure functions over the answers of
``/console/board`` and ``/console/commissions``; nothing is read here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# The states a board card may have that the console knows; one it does not know is asleep.
KNOWN_STATES: tuple[str, ...] = (
    "working", "waiting_user", "idle", "asleep", "compacting", "landing", "resolving", "held", "unlanded",
)
MOODS: dict[str, str] = {
    "waiting_user": "waiting", "held": "waiting", "unlanded": "waiting",
    "working": "busy", "compacting": "busy", "queued": "busy", "landing": "busy", "resolving": "busy",
    "idle": "idle",
    "asleep": "sleeping", "resting": "sleeping",
}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def mood_of(card: Mapping[str, Any]) -> str:
    """Return how a board card stands: ``waiting``, ``busy``, ``idle`` or ``sleeping``."""
    state = card.get("state")
    commission = _mapping(card.get("commission"))
    if state == "asleep" and commission.get("status") in ("resting", "queued"):
        # Nobody is at it, yet it has something in hand.
        return MOODS[commission["status"]]
    return MOODS[state if state in KNOWN_STATES else "asleep"]


def _open_projects(board: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [project for project in _rows(board.get("projects")) if not project.get("archived")]


def _cards(board: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    cards = [card for project in _open_projects(board) for card in _rows(project.get("members"))]
    cards.extend(_rows(board.get("loose")))
    cards.extend(
        card for card in (_mapping(channel.get("card")) for channel in _rows(board.get("channels"))) if card.get("id")
    )
    return cards


def project_may_ask(board: Mapping[str, Any]) -> bool:
    """Return whether NekoPower itself can have a question open: only of a project that has no leader."""
    return any(
        not any(card.get("leader") for card in _rows(project.get("members"))) for project in _open_projects(board)
    )


def _another_may_be_asked(board: Mapping[str, Any]) -> bool:
    """Return whether opening another beside a busy one can be asked of now; it is taken back once nobody is at anything."""
    for project in _open_projects(board):
        members = _rows(project.get("members"))
        if any(card.get("leader") for card in members):
            continue
        if any(_mapping(card.get("commission")).get("status") in ("working", "waiting_user") for card in members):
            return True
    return False


def _project_questions(board: Mapping[str, Any], waiting: Iterable[Mapping[str, Any]]) -> list[str]:
    """Return the project of every question NekoPower itself asks, among the commissions that wait for the user."""
    if not project_may_ask(board):
        return []
    another = _another_may_be_asked(board)
    found: list[str] = []
    for row in waiting:
        ask = _mapping(row.get("ask"))
        if row.get("status") != "waiting_user" or row.get("session_id") or not ask:
            continue
        detail = _mapping(ask.get("detail"))
        about_leader = (
            ask.get("category") == "staffing" and detail.get("action") == "leader" and detail.get("by") == "host"
        )
        if about_leader or (another and detail.get("tool") == "beside"):
            found.append(str(row.get("project") or detail.get("project") or ""))
    return found


def count(board: Mapping[str, Any], waiting_commissions: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Return ``{"busy", "waiting", "first_waiting"}``.

    ``first_waiting`` is who the console names first of those that wait:
    ``name`` where it goes by one (empty for one that goes by what kind it
    is, which ``preset`` tells, or ``label`` for a kind the user made);
    None when nobody waits.
    """
    cards = _cards(board)
    waiting = [card for card in cards if mood_of(card) == "waiting"]
    questions = _project_questions(board, waiting_commissions)
    first: dict[str, str] | None = None
    if waiting:
        card = waiting[0]
        # One another task agent started has its starter's name with a number: the console tells its kind instead.
        name = card.get("title") or ("" if card.get("parent") else card.get("name")) or ""
        first = {"name": str(name), "preset": str(card.get("preset") or ""), "label": str(card.get("label") or "")}
    elif questions:
        first = {"name": questions[0], "preset": "", "label": ""}
    return {
        "busy": sum(1 for card in cards if mood_of(card) == "busy"),
        "waiting": len(waiting) + len(questions),
        "first_waiting": first,
    }
