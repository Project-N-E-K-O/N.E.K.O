"""Removing a workbench project archives the familiar project whose last plugin it was."""

from __future__ import annotations

import types
from typing import Any

import httpx2 as httpx
import pytest

from plugin.server.routes import console_proxy, plugin_projects

pytestmark = pytest.mark.unit


def _project(project_id: str, owner: str | None) -> Any:
    return types.SimpleNamespace(project_id=project_id, familiar_project=owner)


@pytest.fixture
def workbench(monkeypatch: pytest.MonkeyPatch) -> Any:
    state = types.SimpleNamespace(projects=[], removed=[], archived=[], answer=(True, ""))

    async def remove(project_id: str) -> None:
        state.removed.append(project_id)
        state.projects = [item for item in state.projects if item.project_id != project_id]

    async def archive(project: str) -> tuple[bool, str]:
        state.archived.append(project)
        return state.answer

    from plugin.server.infrastructure import authoring_project_store as store

    monkeypatch.setattr(store, "list_records", lambda: list(state.projects))
    monkeypatch.setattr(plugin_projects.service, "remove_project", remove)
    monkeypatch.setattr(console_proxy, "archive_familiar_project", archive)
    return state


async def test_the_last_plugin_of_a_familiar_project_removed_archives_that_project(workbench):
    workbench.projects = [_project("p1", "Weather"), _project("p2", None)]
    answer = await plugin_projects.remove_plugin_project("p1")
    assert workbench.removed == ["p1"] and workbench.archived == ["Weather"]
    assert (answer.familiar_project, answer.familiar_project_archived, answer.familiar_project_kept) == ("Weather", True, None)


async def test_a_familiar_project_with_other_plugins_is_kept(workbench):
    workbench.projects = [_project("p1", "Weather"), _project("p2", "Weather")]
    answer = await plugin_projects.remove_plugin_project("p1")
    assert workbench.removed == ["p1"] and workbench.archived == []
    assert (answer.familiar_project_archived, answer.familiar_project_kept) == (False, "other_plugins")


async def test_a_project_no_familiar_project_owns_archives_nothing_and_a_busy_one_says_why(workbench):
    workbench.projects = [_project("p1", None)]
    answer = await plugin_projects.remove_plugin_project("p1")
    assert workbench.archived == [] and answer.familiar_project is None
    workbench.projects = [_project("p2", "Weather")]
    workbench.answer = (False, "project_busy")
    answer = await plugin_projects.remove_plugin_project("p2")
    # Removed all the same; the familiar project stays where it is, and the answer says why.
    assert workbench.removed == ["p1", "p2"]
    assert (answer.familiar_project_archived, answer.familiar_project_kept) == (False, "project_busy")


async def test_the_console_s_archive_route_is_asked_with_this_launch_s_token(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if b"Busy" in request.content:
            return httpx.Response(409, json={"detail": {"code": "project_busy", "reason": "at_work"}})
        return httpx.Response(200, json={"success": True, "project": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: client)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "tok")
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:9")
    assert await console_proxy.archive_familiar_project("Weather") == (True, "")
    assert await console_proxy.archive_familiar_project("Busy") == (False, "project_busy")
    assert seen[0].url.path == "/console/space/projects/archive"
    assert seen[0].headers[console_proxy.TOKEN_HEADER] == "tok"
    await client.aclose()


async def test_what_is_left_is_read_after_the_removal_and_names_are_compared_as_the_space_compares_them(workbench):
    workbench.projects = [_project("p1", "Weather"), _project("p2", "weather ")]
    first = await plugin_projects.remove_plugin_project("p1")
    assert first.familiar_project_kept == "other_plugins"
    # Removed meanwhile by someone else: the next removal finds none left and archives.
    workbench.projects = [_project("p3", "Weather")]
    last = await plugin_projects.remove_plugin_project("p3")
    assert last.familiar_project_archived is True and workbench.archived == ["Weather"]


async def test_a_store_that_cannot_be_read_once_it_is_removed_leaves_the_familiar_project_and_says_why(workbench, monkeypatch):
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import authoring_project_store as store

    workbench.projects = [_project("p1", "Weather")]
    reads = {"count": 0}

    def records() -> list[Any]:
        reads["count"] += 1
        if reads["count"] > 1:
            raise ServerDomainError(code="PROJECT_STORE_UNREADABLE", message="busy", status_code=503)
        return list(workbench.projects)

    monkeypatch.setattr(store, "list_records", records)
    answer = await plugin_projects.remove_plugin_project("p1")
    assert workbench.removed == ["p1"] and workbench.archived == []
    assert (answer.familiar_project, answer.familiar_project_kept) == ("Weather", "store_unreadable")
