"""Workbench projects written by familiars: the familiar project and the development state.

Covers the two optional record fields (old records keep reading), the binding
to the familiar project's directory, the HTTP settings, and what
the development state keeps a plugin out of: the plugin list says so, the
hot reload watcher skips it, and the main dialogue gets none of its tools.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from plugin import settings
from plugin.core.state import state as runtime_state
from plugin.neko_plugin_cli.core import project as creator
from plugin.server.application import plugin_projects as service
from plugin.server.application.plugins import (
    lifecycle_service,
    operation_lock,
    project_sources,
    query_service,
)
from plugin.server.application.plugins import hot_reload_service
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import authoring_project_store as store
from plugin.server.infrastructure import autostart_approvals, runtime_overrides
from plugin.server.infrastructure.mutation_auth import csrf_token, require_plugin_mutation_access
from plugin.server.routes.plugin_projects import router

ORIGIN = "http://127.0.0.1:48916"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path_factory):
    state_dir = tmp_path_factory.mktemp("state")
    data_root = tmp_path_factory.mktemp("data")
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_dir / "plugins")
    monkeypatch.setattr(
        operation_lock, "_operation_file_lock_path", lambda: state_dir / "operation.lock"
    )
    monkeypatch.setattr(runtime_state, "plugins", {})
    monkeypatch.setattr(autostart_approvals, "_cache", set())
    monkeypatch.setattr(autostart_approvals, "_load_failed", False)
    monkeypatch.setattr(autostart_approvals, "_save_locked", lambda _value: True)
    monkeypatch.setattr(runtime_overrides, "_cache", None)
    monkeypatch.setattr(runtime_overrides, "_load_from_disk", lambda: {})
    monkeypatch.setattr(runtime_overrides, "_save_to_disk", lambda _value: None)
    return data_root / "plugin_dev"


@pytest.fixture
def plugin_dev(isolated, monkeypatch) -> Path:
    import utils.config_manager as config_manager

    isolated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config_manager, "get_plugin_dev_directory", lambda: isolated)
    return isolated.resolve()


def make_client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_plugin_mutation_access] = lambda: None
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_token()},
    )


def scaffold(parent: Path, plugin_id: str) -> Path:
    from plugin.neko_plugin_cli.templates.generator import PluginSpec

    target = parent / plugin_id
    creator.create_project(PluginSpec(plugin_id, quick_start=True), target, repo_root=None)
    return target.resolve()


def write_store(projects: list[dict]) -> None:
    path = store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "projects": projects}), encoding="utf-8")


def saved_projects() -> list[dict]:
    return json.loads(store.store_path().read_text(encoding="utf-8"))["projects"]


def old_record(project_id: str, source: Path) -> dict:
    return {"project_id": project_id, "source_dir": str(source), "added_at": "2026-11-01T00:00:00+00:00"}


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def test_an_old_record_reads_as_no_familiar_project_and_not_in_development(tmp_path):
    write_store([old_record("p1", tmp_path / "a")])

    [record] = store.list_records()

    assert (record.familiar_project, record.familiar_workdir, record.in_development) == (
        None, None, False,
    )


def test_a_write_keeps_old_records_in_their_original_shape(tmp_path):
    original = old_record("p1", tmp_path / "a")
    write_store([original])

    store.add_record(tmp_path / "b")
    store.add_record(
        tmp_path / "c",
        familiar_project="weather",
        familiar_workdir=tmp_path / "weather",
        in_development=True,
    )

    first, second, third = saved_projects()
    # Default values are not written: a store that never used the settings
    # keeps the key set builds before them require.
    assert first == original
    assert second.keys() == {"project_id", "source_dir", "added_at"}
    assert (third["familiar_project"], third["familiar_workdir"], third["in_development"]) == (
        "weather", str(tmp_path / "weather"), True,
    )
    assert [
        (item.familiar_project, item.familiar_workdir, item.in_development)
        for item in store.list_records()
    ] == [(None, None, False), (None, None, False), ("weather", tmp_path / "weather", True)]


def test_settings_round_trip_and_return_to_the_old_shape(tmp_path):
    record = store.add_record(tmp_path / "a")

    before, after = store.update_record(
        record.project_id, familiar=("weather", tmp_path / "w"), in_development=True
    )
    assert (before.in_development, after.in_development) == (False, True)
    assert saved_projects()[0]["familiar_workdir"] == str(tmp_path / "w")

    store.update_record(record.project_id, familiar=None, in_development=False)
    assert saved_projects()[0].keys() == {"project_id", "source_dir", "added_at"}


def test_the_removed_record_carries_its_familiar_project(tmp_path):
    record = store.add_record(
        tmp_path / "a", familiar_project="weather", familiar_workdir=tmp_path / "w"
    )

    removed = store.remove_record(record.project_id)

    assert (removed.familiar_project, removed.familiar_workdir) == ("weather", tmp_path / "w")


def test_an_unchanged_setting_writes_nothing(tmp_path):
    record = store.add_record(tmp_path / "a", in_development=True)
    stamp = store.store_path().stat().st_mtime_ns
    content = store.store_path().read_bytes()

    store.update_record(record.project_id, in_development=True)

    assert store.store_path().read_bytes() == content
    assert store.store_path().stat().st_mtime_ns == stamp


def test_update_of_an_unknown_project_is_not_found():
    with pytest.raises(ServerDomainError) as caught:
        store.update_record("missing", in_development=True)
    assert caught.value.code == "PROJECT_NOT_FOUND"


@pytest.mark.parametrize(
    "extra",
    [
        {"in_development": "yes"},
        {"in_development": 1},
        {"familiar_project": "", "familiar_workdir": "/w"},
        {"familiar_project": 3, "familiar_workdir": "/w"},
        {"familiar_project": "weather"},
        {"familiar_workdir": "/w"},
        {"familiar_project": "weather", "familiar_workdir": "relative/w"},
        {"familiar_project": "weather", "familiar_workdir": "/"},
        {"familiar_project": "weather", "familiar_workdir": "/home/u/../x"},
        {"familiar_project": "   ", "familiar_workdir": "/w"},
        {"familiar_project": "weather", "familiar_workdir": 3},
        {"familiar_project": "weather", "familiar_workdir": "/abs/a\u0000b"},
        {"unknown": True},
    ],
)
def test_malformed_settings_are_refused_not_dropped(tmp_path, extra):
    write_store([{**old_record("p1", tmp_path / "a"), **extra}])

    with pytest.raises(ServerDomainError) as caught:
        store.list_records()
    assert caught.value.code == "PROJECT_STORE_INVALID"


def test_an_unresolvable_familiar_workdir_reads_as_an_invalid_binding(tmp_path):
    record = store.ProjectRecord(
        "p1", tmp_path, "t", familiar_project="w", familiar_workdir=Path("/abs/a\x00b")
    )

    assert service.familiar_binding(record) == "invalid"


def test_the_plugin_dev_directory_is_below_the_data_root(monkeypatch, tmp_path):
    import types

    import utils.config_manager as config_manager

    monkeypatch.setattr(
        config_manager,
        "get_config_manager",
        lambda *_a, **_kw: types.SimpleNamespace(app_docs_dir=str(tmp_path)),
    )

    assert config_manager.get_plugin_dev_directory() == tmp_path / "plugin_dev"


def test_null_familiar_project_reads_as_none(tmp_path):
    write_store([
        {**old_record("p1", tmp_path / "a"), "familiar_project": None, "familiar_workdir": None}
    ])

    assert store.list_records()[0].familiar_project is None


# ---------------------------------------------------------------------------
# The binding
# ---------------------------------------------------------------------------


def _binding(source: Path, workdir: Path | None) -> str | None:
    record = store.ProjectRecord(
        "p1",
        source,
        "t",
        familiar_project=None if workdir is None else "weather",
        familiar_workdir=workdir,
    )
    return service.familiar_binding(record)


def test_no_familiar_project_has_no_binding(tmp_path):
    assert _binding(tmp_path, None) is None


def test_the_familiar_project_directory_and_one_right_below_it_are_bound(plugin_dev):
    project_dir = plugin_dev / "weather"
    (project_dir / "weather_tool").mkdir(parents=True)

    assert _binding(project_dir, project_dir) == "valid"
    assert _binding(project_dir / "weather_tool", project_dir) == "valid"


def test_an_existing_plugin_outside_plugin_dev_is_bound_to_its_own_directory(tmp_path):
    # A familiar that takes over an existing plugin works in that plugin's directory.
    existing = tmp_path / "Projects" / "old_tool"
    existing.mkdir(parents=True)

    assert _binding(existing, existing) == "valid"


def test_a_directory_elsewhere_is_not_bound(plugin_dev, tmp_path):
    (plugin_dev / "other" / "weather_tool").mkdir(parents=True)
    (plugin_dev / "weather").mkdir()
    (tmp_path / "weather" / "weather_tool").mkdir(parents=True)
    project_dir = plugin_dev / "weather"

    assert _binding(plugin_dev / "other" / "weather_tool", project_dir) == "invalid"
    assert _binding(tmp_path / "weather" / "weather_tool", project_dir) == "invalid"
    # The parent of the familiar project directory is not inside it.
    assert _binding(plugin_dev, project_dir) == "invalid"


def test_two_levels_below_is_not_bound(plugin_dev):
    nested = plugin_dev / "weather" / "group" / "weather_tool"
    nested.mkdir(parents=True)

    assert _binding(nested, plugin_dev / "weather") == "invalid"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_link_into_the_familiar_project_does_not_bind_its_target(plugin_dev, tmp_path):
    outside = tmp_path / "outside" / "weather_tool"
    outside.mkdir(parents=True)
    project_dir = plugin_dev / "weather"
    project_dir.mkdir()
    link = project_dir / "weather_tool"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not permitted here")

    # A registered directory is resolved, so the record holds the target.
    assert _binding(link.resolve(), project_dir) == "invalid"
    # A record that still names the link: what it points to now decides.
    assert _binding(link, project_dir) == "invalid"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_linked_project_directory_binds_what_is_inside_it(plugin_dev, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "weather_tool").mkdir(parents=True)
    project_dir = plugin_dev / "weather"
    try:
        project_dir.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not permitted here")

    assert _binding(project_dir / "weather_tool", project_dir) == "valid"
    # A registered project directory is stored resolved: this is the real record.
    assert _binding(elsewhere / "weather_tool", project_dir) == "valid"


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
async def test_a_project_created_through_a_linked_data_root_is_bound(tmp_path):
    real_root = tmp_path / "real_data"
    (real_root / "plugin_dev" / "weather").mkdir(parents=True)
    linked_root = tmp_path / "linked_data"
    try:
        linked_root.symlink_to(real_root, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not permitted here")
    workdir = linked_root / "plugin_dev" / "weather"
    async with make_client() as http:
        created = await http.post(
            "/plugin-projects/create",
            json=_create_body(
                workdir, "weather_tool", familiar_project="weather", familiar_workdir=str(workdir)
            ),
        )
        assert created.status_code == 201, created.text
        [listed] = (await http.get("/plugin-projects")).json()

    # The project directory is stored resolved, the familiar's as it was given.
    assert listed["source_dir"] == str((real_root / "plugin_dev" / "weather" / "weather_tool").resolve())
    assert listed["familiar_workdir"] == str(workdir)
    assert listed["binding"] == "valid"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _create_body(parent: Path, plugin_id: str, **extra) -> dict:
    return {"parent_dir": str(parent), "plugin_id": plugin_id, "name": plugin_id, **extra}


@pytest.mark.asyncio
async def test_a_person_creates_a_project_out_of_development(tmp_path):
    async with make_client() as http:
        created = await http.post("/plugin-projects/create", json=_create_body(tmp_path, "by_hand"))
        assert created.status_code == 201, created.text
        [listed] = (await http.get("/plugin-projects")).json()

    assert (
        listed["familiar_project"], listed["familiar_workdir"], listed["binding"], listed["in_development"]
    ) == (None, None, None, False)
    assert saved_projects()[0].keys() == {"project_id", "source_dir", "added_at"}


@pytest.mark.asyncio
async def test_a_familiar_project_starts_in_development_and_bound(plugin_dev):
    parent = plugin_dev / "weather"
    parent.mkdir()
    async with make_client() as http:
        created = await http.post(
            "/plugin-projects/create",
            json=_create_body(
                parent, "weather_tool", familiar_project="weather", familiar_workdir=str(parent)
            ),
        )
        assert created.status_code == 201, created.text
        [listed] = (await http.get("/plugin-projects")).json()

    assert (
        listed["familiar_project"], listed["familiar_workdir"], listed["binding"], listed["in_development"]
    ) == ("weather", str(parent), "valid", True)


@pytest.mark.asyncio
async def test_register_takes_the_settings_and_an_explicit_state_wins(plugin_dev, tmp_path):
    source = scaffold(plugin_dev / "weather", "weather_tool")
    async with make_client() as http:
        registered = await http.post(
            "/plugin-projects/register",
            json={
                "source_dir": str(source),
                "familiar_project": "weather",
                "familiar_workdir": str(source.parent),
                "in_development": False,
            },
        )
    assert registered.status_code == 201, registered.text
    body = registered.json()
    assert (body["familiar_project"], body["binding"], body["in_development"]) == (
        "weather", "valid", False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "familiar",
    [
        {"familiar_project": "weather", "familiar_workdir": None},
        {"familiar_project": None, "familiar_workdir": "/abs/weather"},
        {"familiar_project": "weather"},
        {"familiar_project": "", "familiar_workdir": "/abs/weather"},
        {"familiar_project": "x\ny", "familiar_workdir": "/abs/weather"},
        {"familiar_project": "n" * 129, "familiar_workdir": "/abs/weather"},
        {"familiar_project": "weather", "familiar_workdir": "relative/weather"},
        {"familiar_project": "weather", "familiar_workdir": "/abs/../weather"},
        {"familiar_project": "weather", "familiar_workdir": ""},
        {"familiar_project": "weather", "familiar_workdir": "/abs/a\u0000b"},
        {"familiar_project": "weather", "familiar_workdir": "/abs/a\nb"},
        {"familiar_project": "weather", "familiar_workdir": "/"},
        {"familiar_workdir": "/abs/weather"},
    ],
)
async def test_an_unusable_familiar_project_is_refused(tmp_path, familiar):
    record = store.add_record(tmp_path)
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/familiar-project", json=familiar
        )
        created = await http.post(
            "/plugin-projects/create", json=_create_body(tmp_path, "never_written", **familiar)
        )
        registered = await http.post(
            "/plugin-projects/register", json={"source_dir": str(tmp_path), **familiar}
        )
    for answer in (response, created, registered):
        assert answer.status_code == 400, answer.text
        assert answer.json()["detail"]["code"] == "INVALID_FAMILIAR_PROJECT"
    assert not (tmp_path / "never_written").exists()
    assert store.list_records() == [record]


@pytest.mark.asyncio
async def test_every_entry_point_drops_whitespace_around_the_familiar_project(tmp_path):
    padded = {"familiar_project": "  weather ", "familiar_workdir": f" {tmp_path / 'weather'}  "}
    record = store.add_record(scaffold(tmp_path / "a", "set_tool"))
    (tmp_path / "b").mkdir()
    async with make_client() as http:
        await http.put(f"/plugin-projects/{record.project_id}/familiar-project", json=padded)
        created = await http.post(
            "/plugin-projects/create", json=_create_body(tmp_path / "b", "created_tool", **padded)
        )
        registered = await http.post(
            "/plugin-projects/register",
            json={"source_dir": str(scaffold(tmp_path / "c", "registered_tool")), **padded},
        )
    assert (created.status_code, registered.status_code) == (201, 201), (created.text, registered.text)
    saved = [(r.familiar_project, r.familiar_workdir) for r in store.list_records()]
    assert saved == [("weather", tmp_path / "weather")] * 3


@pytest.mark.asyncio
async def test_familiar_project_can_be_set_and_cleared_without_touching_the_state(plugin_dev, tmp_path):
    source = scaffold(plugin_dev / "weather", "weather_tool")
    record = store.add_record(source, in_development=True)
    async with make_client() as http:
        url = f"/plugin-projects/{record.project_id}/familiar-project"
        set_ = await http.put(
            url, json={"familiar_project": "weather", "familiar_workdir": str(source.parent)}
        )
        moved = await http.put(
            url, json={"familiar_project": "news", "familiar_workdir": str(tmp_path / "news")}
        )
        lone_nulls = [
            await http.put(url, json={"familiar_project": None}),
            await http.put(url, json={"familiar_workdir": None}),
        ]
        still_bound = store.list_records()[0].familiar_project
        cleared = await http.put(url, json={"familiar_project": None, "familiar_workdir": None})
        missing = await http.put(url, json={})

    assert (set_.json()["binding"], set_.json()["in_development"]) == ("valid", True)
    assert set_.json()["familiar_workdir"] == str(source.parent)
    # A mismatch is reported, never repaired.
    assert moved.json()["binding"] == "invalid"
    assert (cleared.json()["familiar_project"], cleared.json()["binding"]) == (None, None)
    assert cleared.json()["in_development"] is True
    assert store.list_records()[0].source_dir == source
    assert missing.status_code == 422
    # A lone null clears nothing: both nulls are needed.
    assert [answer.status_code for answer in lone_nulls] == [422, 422]
    assert still_bound == "news"


class _FakeLifecycle:
    def __init__(self, result=None, error: ServerDomainError | None = None) -> None:
        self.calls: list[tuple[str, bool]] = []
        self._result = result or {"success": True}
        self._error = error

    async def reload_plugin(
        self, plugin_id: str, *, only_if_running: bool = False, skip_in_development: bool = False
    ):
        self.calls.append((plugin_id, only_if_running))
        if self._error is not None:
            raise self._error
        return self._result


def _loaded(record: store.ProjectRecord, plugin_id: str) -> None:
    runtime_state.plugins[plugin_id] = {
        "id": plugin_id,
        "source": "project",
        "project_id": record.project_id,
        "source_dir": str(record.source_dir),
    }


@pytest.fixture
def lifecycle(monkeypatch):
    fake = _FakeLifecycle()
    monkeypatch.setattr(lifecycle_service, "PluginLifecycleService", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_switching_a_running_plugin_reloads_it_once(tmp_path, monkeypatch, lifecycle):
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: True)
    async with make_client() as http:
        url = f"/plugin-projects/{record.project_id}/in-development"
        on = await http.put(url, json={"in_development": True})
        again = await http.put(url, json={"in_development": True})
        off = await http.put(url, json={"in_development": False})

    assert on.status_code == 200, on.text
    assert (on.json()["in_development"], again.json()["in_development"]) == (True, True)
    assert off.json()["in_development"] is False
    # Only the two real changes reload.
    assert lifecycle.calls == [("demo_tool", True), ("demo_tool", True)]
    assert store.list_records()[0].in_development is False


@pytest.mark.asyncio
async def test_switching_a_stopped_plugin_does_not_start_it(tmp_path, monkeypatch, lifecycle):
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: False)
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )

    assert response.json()["in_development"] is True
    assert lifecycle.calls == []
    assert store.list_records()[0].in_development is True


@pytest.mark.asyncio
@pytest.mark.parametrize("turn_on", [True, False])
async def test_a_source_that_cannot_reload_leaves_the_plugin_stopped(tmp_path, monkeypatch, turn_on):
    """The real reload refuses a broken source before stopping; the switch stops it instead."""
    source = scaffold(tmp_path, "demo_tool")
    record = store.add_record(source, in_development=not turn_on)
    _loaded(record, "demo_tool")
    (source / "__init__.py").write_text("def broken(:\n", encoding="utf-8")
    running = {"demo_tool"}
    stopped: list[str] = []

    async def stop(self, plugin_id, **_kwargs):
        stopped.append(plugin_id)
        running.discard(plugin_id)
        return {"success": True}

    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", stop)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda pid: pid in running)
    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", lambda pid: pid in running)
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development",
            json={"in_development": turn_on},
        )

    assert response.status_code == 200, response.text
    # Stopping clears the tools the old instance registered with the main dialogue.
    assert stopped == ["demo_tool"]
    assert response.json()["in_development"] is turn_on
    assert response.json()["running"] is False
    assert store.list_records()[0].in_development is turn_on


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
async def test_a_reload_failing_outside_domain_errors_also_stops_the_plugin(tmp_path, monkeypatch):
    """A .py link that loops makes the real preflight raise RuntimeError on Python 3.11."""
    source = scaffold(tmp_path, "demo_tool")
    record = store.add_record(source)
    _loaded(record, "demo_tool")
    try:
        (source / "loop.py").symlink_to("loop.py")
    except OSError:
        pytest.skip("symbolic links are not permitted here")
    running = {"demo_tool"}
    stopped: list[str] = []

    async def stop(self, plugin_id, **_kwargs):
        stopped.append(plugin_id)
        running.discard(plugin_id)
        return {"success": True}

    async def reload_raising(self, plugin_id, **_kwargs):
        raise RuntimeError("Symlink loop")

    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", stop)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda pid: pid in running)
    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", lambda pid: pid in running)
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )
        assert response.status_code == 200, response.text
        assert stopped == ["demo_tool"]
        assert response.json()["running"] is False

        # The same with any other exception the reload raises.
        running.add("demo_tool")
        stopped.clear()
        monkeypatch.setattr(
            lifecycle_service.PluginLifecycleService, "reload_plugin", reload_raising
        )
        off = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": False}
        )
    assert off.status_code == 200, off.text
    assert stopped == ["demo_tool"]
    assert store.list_records()[0].in_development is False


@pytest.mark.asyncio
async def test_a_plugin_that_does_not_stop_after_a_failed_reload_is_reported(tmp_path, monkeypatch):
    fake = _FakeLifecycle(error=ServerDomainError(code="X", message="boom", status_code=400))

    async def refuse(plugin_id, **_kwargs):
        return {"success": False}

    fake.stop_plugin = refuse
    monkeypatch.setattr(lifecycle_service, "PluginLifecycleService", lambda: fake)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: True)
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "PROJECT_STOP_FAILED"
    # Still running as before, so the record says so again ...
    assert store.list_records()[0].in_development is False

    # ... and a retry is a real change that tries the reload again.
    async with make_client() as http:
        retried = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )
    assert retried.status_code == 409
    assert fake.calls == [("demo_tool", True), ("demo_tool", True)]


def _stop_recorder(fake: _FakeLifecycle) -> list[str]:
    stopped: list[str] = []

    async def stop(plugin_id, **_kwargs):
        stopped.append(plugin_id)
        return {"success": True}

    fake.stop_plugin = stop
    return stopped


@pytest.mark.asyncio
async def test_a_held_project_refuses_the_switch_of_a_running_plugin(tmp_path, monkeypatch, lifecycle):
    """A build, check or dependency task holds the project: nothing is saved, reloaded or stopped."""
    from plugin.server.application import plugin_project_commands as commands

    stopped = _stop_recorder(lifecycle)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: True)
    monkeypatch.setattr(commands, "project_operation_name", lambda _project_id: "python-packages-sync")
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "PLUGIN_OPERATION_BUSY"
    assert store.list_records()[0].in_development is False
    assert lifecycle.calls == []
    assert stopped == []


@pytest.mark.asyncio
async def test_a_held_project_still_lets_a_stopped_plugin_switch(tmp_path, monkeypatch, lifecycle):
    from plugin.server.application import plugin_project_commands as commands

    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: False)
    monkeypatch.setattr(commands, "project_operation_name", lambda _project_id: "python-packages-sync")
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )

    assert response.status_code == 200, response.text
    assert store.list_records()[0].in_development is True
    assert lifecycle.calls == []


@pytest.mark.asyncio
async def test_a_project_taken_during_the_switch_keeps_the_running_plugin(tmp_path, monkeypatch):
    """Another process takes the project after the check: the reload is refused as busy."""
    from plugin.server.domain.plugin_project_errors import ProjectErrorCode

    fake = _FakeLifecycle(
        error=ServerDomainError(code=ProjectErrorCode.PLUGIN_OPERATION_BUSY, message="busy", status_code=409)
    )
    stopped = _stop_recorder(fake)
    monkeypatch.setattr(lifecycle_service, "PluginLifecycleService", lambda: fake)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: True)
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")
    async with make_client() as http:
        response = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "PLUGIN_OPERATION_BUSY"
    assert fake.calls == [("demo_tool", True)]
    assert stopped == []
    assert store.list_records()[0].in_development is False


@pytest.mark.asyncio
async def test_a_stop_failing_outside_domain_errors_also_puts_the_record_back(tmp_path, monkeypatch):
    fake = _FakeLifecycle(error=ServerDomainError(code="X", message="boom", status_code=400))

    async def broken_stop(plugin_id, **_kwargs):
        raise IndexError("host table")

    fake.stop_plugin = broken_stop
    monkeypatch.setattr(lifecycle_service, "PluginLifecycleService", lambda: fake)
    monkeypatch.setattr(lifecycle_service, "plugin_is_running_sync", lambda _pid: True)
    record = store.add_record(scaffold(tmp_path, "demo_tool"))
    _loaded(record, "demo_tool")

    with pytest.raises(IndexError):
        await service.set_project_development(record.project_id, True)
    assert store.list_records()[0].in_development is False


@pytest.mark.asyncio
async def test_a_queued_automatic_reload_rechecks_the_development_state(tmp_path, monkeypatch):
    record = _register_running(tmp_path, "dev_tool", in_development=False)
    calls: list[tuple[str, str]] = []

    async def stop(self, plugin_id, **_kwargs):
        calls.append(("stop", plugin_id))
        return {"success": True}

    async def start(self, plugin_id, **_kwargs):
        calls.append(("start", plugin_id))
        return {"success": True}

    async def no_preflight(_plugin_id):
        return None

    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "stop_plugin", stop)
    monkeypatch.setattr(lifecycle_service.PluginLifecycleService, "start_plugin", start)
    monkeypatch.setattr(lifecycle_service, "_preflight_project_source", no_preflight)
    monkeypatch.setattr(lifecycle_service, "_plugin_is_running_sync", lambda _pid: True)
    lifecycle = lifecycle_service.PluginLifecycleService()
    # Switched on after the watcher collected the plugin.
    store.update_record(record.project_id, in_development=True)

    result = await lifecycle.reload_plugin(
        "dev_tool", only_if_running=True, skip_in_development=True
    )
    assert (result["skipped"], result["reason"]) == (True, "in_development")
    assert calls == []

    # The switch's own reload is not affected.
    await lifecycle.reload_plugin("dev_tool", only_if_running=True)
    assert calls == [("stop", "dev_tool"), ("start", "dev_tool")]


@pytest.mark.asyncio
async def test_development_of_an_unknown_project_is_not_found():
    async with make_client() as http:
        response = await http.put(
            "/plugin-projects/nope/in-development", json={"in_development": True}
        )
        bad = await http.put("/plugin-projects/nope/in-development", json={"in_development": "on"})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_settings_routes_use_the_plugin_mutation_guard(tmp_path):
    app = FastAPI()
    app.include_router(router)
    record = store.add_record(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url=ORIGIN,
        headers={"Origin": "https://evil.example"},
    ) as http:
        development = await http.put(
            f"/plugin-projects/{record.project_id}/in-development", json={"in_development": True}
        )
        familiar = await http.put(
            f"/plugin-projects/{record.project_id}/familiar-project",
            json={"familiar_project": "weather", "familiar_workdir": str(tmp_path)},
        )
    assert development.status_code == familiar.status_code == 403
    assert store.list_records()[0] == record


# ---------------------------------------------------------------------------
# What the development state keeps a plugin out of
# ---------------------------------------------------------------------------


def _register_running(tmp_path: Path, plugin_id: str, *, in_development: bool) -> store.ProjectRecord:
    record = store.add_record(scaffold(tmp_path, plugin_id), in_development=in_development)
    _loaded(record, plugin_id)
    runtime_state.plugins[plugin_id]["config_path"] = str(record.source_dir / "plugin.toml")
    return record


def test_plugin_in_development_follows_the_store(tmp_path):
    record = _register_running(tmp_path, "dev_tool", in_development=True)
    runtime_state.plugins["installed"] = {"id": "installed", "config_path": "x"}

    assert project_sources.plugin_in_development("dev_tool") is True
    assert project_sources.plugin_in_development("installed") is False
    assert project_sources.plugin_in_development("unknown") is False
    store.update_record(record.project_id, in_development=False)
    assert project_sources.plugin_in_development("dev_tool") is False


def test_an_unreadable_store_keeps_every_project_plugin_in_development(tmp_path):
    _register_running(tmp_path, "dev_tool", in_development=False)
    runtime_state.plugins["installed"] = {"id": "installed", "config_path": "x"}
    store.store_path().write_text("{not json", encoding="utf-8")

    assert project_sources.plugin_in_development("dev_tool") is True
    assert project_sources.plugin_in_development("installed") is False


def _register_without_record(parent: Path, plugin_id: str) -> None:
    """A project plugin still registered after its record went away."""
    record = store.add_record(scaffold(parent, plugin_id))
    _loaded(record, plugin_id)
    store.remove_record(record.project_id)


def test_a_plugin_dev_plugin_without_a_store_file_is_in_development(plugin_dev, tmp_path):
    _register_without_record(plugin_dev / "weather", "dev_tool")
    _register_without_record(tmp_path, "elsewhere_tool")
    store.store_path().unlink()

    assert project_sources.plugin_in_development("dev_tool") is True
    assert project_sources.plugin_in_development("elsewhere_tool") is False


def test_a_plugin_dev_plugin_missing_from_the_store_is_in_development(plugin_dev, tmp_path):
    _register_without_record(plugin_dev / "weather", "dev_tool")
    _register_without_record(tmp_path, "elsewhere_tool")
    _register_running(tmp_path, "done_tool", in_development=False)
    runtime_state.plugins["installed"] = {"id": "installed", "name": "installed"}
    assert store.store_path().is_file()

    assert project_sources.plugin_in_development("dev_tool") is True
    assert project_sources.plugin_in_development("elsewhere_tool") is False
    assert project_sources.plugin_in_development("done_tool") is False
    assert project_sources.plugin_in_development("installed") is False
    for builder in (query_service._build_plugin_list_sync, query_service._build_plugin_summary_sync):
        listed = {item["id"]: item.get("in_development") for item in builder()}
        assert listed == {
            "dev_tool": True, "elsewhere_tool": False, "done_tool": False, "installed": False,
        }


def test_an_undecidable_plugin_dev_location_counts_as_in_development(tmp_path, monkeypatch):
    import utils.config_manager as config_manager

    def broken():
        raise RuntimeError("no data root")

    monkeypatch.setattr(config_manager, "get_plugin_dev_directory", broken)
    _register_without_record(tmp_path, "unknown_place")
    _register_running(tmp_path, "done_tool", in_development=False)

    assert project_sources.plugin_in_development("unknown_place") is True
    assert project_sources.plugin_in_development("done_tool") is False


def test_a_recorded_plugin_dev_plugin_follows_its_record(plugin_dev):
    record = _register_running(plugin_dev / "weather", "dev_tool", in_development=False)

    assert project_sources.plugin_in_development("dev_tool") is False
    store.update_record(record.project_id, in_development=True)
    assert project_sources.plugin_in_development("dev_tool") is True


def test_hot_reload_skips_a_plugin_dev_plugin_without_a_record(plugin_dev, tmp_path, monkeypatch):
    _register_without_record(plugin_dev / "weather", "dev_tool")
    _register_without_record(tmp_path, "elsewhere_tool")
    runtime_state.plugins["dev_tool"]["config_path"] = str(plugin_dev / "weather" / "dev_tool" / "plugin.toml")
    runtime_state.plugins["elsewhere_tool"]["config_path"] = str(tmp_path / "elsewhere_tool" / "plugin.toml")
    monkeypatch.setattr(hot_reload_service, "plugin_is_running_sync", lambda _pid: True)
    watcher = hot_reload_service.PluginHotReloadService(_FakeLifecycle())

    assert [target.plugin_id for target in watcher._collect_targets_sync()] == ["elsewhere_tool"]


def test_the_plugin_list_says_which_plugins_are_in_development(tmp_path, monkeypatch):
    _register_running(tmp_path, "dev_tool", in_development=True)
    _register_running(tmp_path, "done_tool", in_development=False)
    runtime_state.plugins["installed"] = {"id": "installed", "name": "installed"}

    for builder in (query_service._build_plugin_list_sync, query_service._build_plugin_summary_sync):
        listed = {item["id"]: item.get("in_development") for item in builder()}
        assert listed == {"dev_tool": True, "done_tool": False, "installed": False}


def test_a_fallback_card_keeps_the_development_state(tmp_path, monkeypatch):
    _register_running(tmp_path, "dev_tool", in_development=True)
    _register_running(tmp_path, "done_tool", in_development=False)

    def broken(**_kwargs):
        raise ServerDomainError(code="BROKEN", message="boom", status_code=500)

    monkeypatch.setattr(query_service, "_prepare_plugin_projection", broken)
    # The full list is what the familiar side reads (``PluginCatalog``).
    listed = {item["id"]: item["in_development"] for item in query_service._build_plugin_list_sync()}
    assert listed == {"dev_tool": True, "done_tool": False}


def test_hot_reload_skips_plugins_in_development_and_resumes_after(tmp_path, monkeypatch):
    dev = _register_running(tmp_path, "dev_tool", in_development=True)
    _register_running(tmp_path, "done_tool", in_development=False)
    monkeypatch.setattr(hot_reload_service, "plugin_is_running_sync", lambda _pid: True)
    watcher = hot_reload_service.PluginHotReloadService(_FakeLifecycle())

    assert [target.plugin_id for target in watcher._collect_targets_sync()] == ["done_tool"]

    store.update_record(dev.project_id, in_development=False)
    assert sorted(target.plugin_id for target in watcher._collect_targets_sync()) == [
        "dev_tool", "done_tool",
    ]


@pytest.mark.asyncio
async def test_hot_reload_never_reloads_a_plugin_in_development(tmp_path, monkeypatch):
    record = _register_running(tmp_path, "dev_tool", in_development=True)
    monkeypatch.setattr(hot_reload_service, "plugin_is_running_sync", lambda _pid: True)
    monkeypatch.setattr(hot_reload_service, "PLUGIN_HOT_RELOAD_DEBOUNCE", 0.0)
    fake = _FakeLifecycle()
    watcher = hot_reload_service.PluginHotReloadService(fake)
    import asyncio

    stop = asyncio.Event()
    await watcher._tick(stop)
    (record.source_dir / "extra.py").write_text("VALUE = 2\n", encoding="utf-8")
    await watcher._tick(stop)
    await watcher._tick(stop)

    assert fake.calls == []
    assert watcher._pending == {}
