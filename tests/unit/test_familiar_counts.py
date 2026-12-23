# -*- coding: utf-8 -*-
"""The numbers beside the master switch in the quick panel are the console's numbers.

``main_routers/familiar_counts.py`` counts as the console's page of task
agents does. The console decides; what it decides by is read out of its
sources here, so that the two cannot part ways without this failing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx2 as httpx
import pytest

from main_routers import familiar_counts

ROOT = Path(__file__).resolve().parents[2]
POWER = ROOT / "frontend" / "plugin-manager" / "src" / "components" / "power"


def card(state: str, **more: Any) -> dict[str, Any]:
    return {"id": more.pop("id", state), "state": state, "commission": None, "name": "", "title": "", "parent": None,
            "preset": "general", "leader": False, **more}


def project(*members: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"name": more.pop("name", "shop"), "archived": False, "members": list(members), **more}


def test_a_card_stands_as_the_console_says_it_does():
    members = (POWER / "colony" / "members.ts").read_text(encoding="utf-8")
    table = re.search(r"const MOODS[^{]*\{(.*?)\n\}", members, re.S).group(1)
    moods = dict(re.findall(r"(\w+): '(\w+)'", table))
    # A look of the console's own, of one that is not there yet: no card has it, it is counted among the questions.
    unborn = moods.pop("unborn")
    assert unborn == "waiting"
    assert familiar_counts.MOODS == moods

    looks = re.search(r"const LOOKS = \[(.*?)\]", (POWER / "powerFormat.ts").read_text(encoding="utf-8"), re.S).group(1)
    assert familiar_counts.KNOWN_STATES == tuple(re.findall(r"'(\w+)'", looks))


@pytest.mark.parametrize(
    "state, commission, mood",
    [
        ("working", "working", "busy"), ("waiting_user", "waiting_user", "waiting"), ("idle", None, "idle"),
        # Nobody is at it, but it waits its turn, or until a time it set.
        ("asleep", "queued", "busy"), ("asleep", "resting", "sleeping"), ("asleep", None, "sleeping"),
        # Done, and the user says whether it lands.
        ("held", None, "waiting"), ("unlanded", None, "waiting"),
        # One this process does not know, from a newer agent process.
        ("dancing", None, "sleeping"),
    ],
)
def test_how_one_stands(state, commission, mood):
    assert familiar_counts.mood_of(card(state, commission={"status": commission} if commission else None)) == mood


def test_everyone_on_the_board_is_counted_but_those_of_archived_projects():
    board = {
        "projects": [
            project(card("working"), card("waiting_user", id="a"), card("idle")),
            project(card("working"), card("waiting_user"), archived=True),
        ],
        "loose": [card("compacting"), card("asleep")],
        "channels": [{"card": card("working")}, {"card": None}],
    }
    assert familiar_counts.count(board) == {
        "busy": 3, "waiting": 1, "first_waiting": {"name": "", "preset": "general", "label": ""},
    }


def test_nobody_there_is_nobody_at_work():
    assert familiar_counts.count({"projects": [], "loose": []}) == {"busy": 0, "waiting": 0, "first_waiting": None}


@pytest.mark.parametrize(
    "named, expected",
    [
        ({"title": "The tester", "name": "shop/scout"}, "The tester"),
        ({"name": "shop/scout"}, "shop/scout"),
        # Its name is its starter's with a number: it goes by its kind.
        ({"name": "shop/boss-2", "parent": "s1"}, ""),
    ],
)
def test_who_waits_first_goes_by_the_name_the_console_gives_it(named, expected):
    board = {"projects": [], "loose": [card("idle"), card("waiting_user", preset="scout", label="Scout", **named), card("held")]}
    counted = familiar_counts.count(board)
    assert counted["waiting"] == 2
    assert counted["first_waiting"] == {"name": expected, "preset": "scout", "label": "Scout"}


BESIDE = {"status": "waiting_user", "session_id": "", "project": "shop", "ask": {"detail": {"tool": "beside"}}}
LEADER = {
    "status": "waiting_user", "session_id": "", "project": "",
    "ask": {"category": "staffing", "detail": {"action": "leader", "by": "host", "project": "shop"}},
}


def test_a_question_of_nekopower_itself_waits_for_the_user_as_well():
    board = {"projects": [project(card("working", commission={"status": "working"}))], "loose": []}

    assert familiar_counts.project_may_ask(board) is True
    counted = familiar_counts.count(board, [BESIDE, LEADER, {**BESIDE, "session_id": "s1"}, {**BESIDE, "ask": None}])
    # Not the one of a task agent (it is on that one's card), nor one without a question.
    assert counted == {"busy": 1, "waiting": 2, "first_waiting": {"name": "shop", "preset": "", "label": ""}}

    # Whether another is to be opened beside a busy one is taken back once that one is done.
    calm = {"projects": [project(card("idle"))], "loose": []}
    assert familiar_counts.count(calm, [BESIDE, LEADER])["waiting"] == 1

    # A project with a leader is asked neither.
    led = {"projects": [project(card("working", leader=True, commission={"status": "working"}))], "loose": []}
    assert familiar_counts.project_may_ask(led) is False
    assert familiar_counts.count(led, [BESIDE, LEADER])["waiting"] == 0


@pytest.fixture
def router():
    from main_routers import agent_router

    return agent_router


def _client(answers: dict[str, Any], calls: list[tuple[str, Any]]):
    """Stands in for the pool to the agent process: what each path answers (an exception is raised, a number is a status)."""
    client = MagicMock()

    async def get(url: str, params: Any = None, headers: Any = None, timeout: Any = None):
        path = url.split("/console/", 1)[1]
        calls.append((path, params, headers))
        answer = answers[path]
        if isinstance(answer, Exception):
            raise answer
        response = MagicMock()
        response.status_code = answer if isinstance(answer, int) else 200
        response.is_success = not isinstance(answer, int)
        response.json = MagicMock(return_value=answer)
        return response

    client.get = get
    return client


async def test_the_page_is_told_the_numbers_and_nothing_else_of_the_board(router, monkeypatch):
    from config import AUTOSTART_CSRF_TOKEN

    board = {"success": True, "revision": "r", "projects": [project(card("working", commission={"status": "working"}))], "loose": []}
    calls: list[Any] = []
    monkeypatch.setattr(router, "_get_http_client", lambda: _client({"board": board, "commissions": {"commissions": [BESIDE]}}, calls))

    assert await router.proxy_familiar_counts() == {
        "success": True, "busy": 1, "waiting": 1, "first_waiting": {"name": "shop", "preset": "", "label": ""},
    }
    assert [(path, params) for path, params, _ in calls] == [("board", None), ("commissions", {"status": "waiting_user"})]
    assert all(headers == {"X-CSRF-Token": AUTOSTART_CSRF_TOKEN} for *_, headers in calls)


async def test_no_question_can_be_there_and_none_is_looked_for(router, monkeypatch):
    calls: list[Any] = []
    monkeypatch.setattr(router, "_get_http_client", lambda: _client({"board": {"projects": [], "loose": [card("idle")]}}, calls))

    assert (await router.proxy_familiar_counts())["waiting"] == 0
    assert [path for path, *_ in calls] == ["board"]


@pytest.mark.parametrize(
    "answers",
    [
        {"board": httpx.ConnectError("refused")},
        {"board": 503},
        # The board alone would leave a question out: no numbers are told rather than too few.
        {"board": {"projects": [project(card("idle"))], "loose": []}, "commissions": httpx.ReadTimeout("slow")},
        {"board": {"projects": [project(card("idle"))], "loose": []}, "commissions": 500},
    ],
)
async def test_what_could_not_be_read_is_not_told_as_nobody(router, monkeypatch, answers):
    monkeypatch.setattr(router, "_get_http_client", lambda: _client(answers, []))

    answer = await router.proxy_familiar_counts()

    assert answer.status_code == 502
    told = json.loads(answer.body)
    assert told["success"] is False and "busy" not in told and "waiting" not in told


async def test_the_page_is_answered_while_it_still_waits(router, monkeypatch):
    import asyncio

    source = (ROOT / "static" / "avatar" / "avatar-ui-menu-power.js").read_text(encoding="utf-8")
    waits = int(re.search(r"COUNTS_TIMEOUT_MS = (\d+)", source).group(1)) / 1000
    assert router._FAMILIAR_COUNTS_DEADLINE_S < waits

    async def get(*_args: Any, **_kwargs: Any):
        await asyncio.Event().wait()

    client = MagicMock()
    client.get = get
    monkeypatch.setattr(router, "_get_http_client", lambda: client)
    monkeypatch.setattr(router, "_FAMILIAR_COUNTS_DEADLINE_S", 0.01)

    assert (await asyncio.wait_for(router.proxy_familiar_counts(), 5)).status_code == 502


def test_the_route_only_reads(router):
    routes = {route.path: route for route in router.router.routes}
    assert routes["/api/agent/familiars/counts"].methods == {"GET"}
