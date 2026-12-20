"""Workbench package routes, leases and task lifetime without network installs."""
from __future__ import annotations

import asyncio
import dataclasses
import shutil
import subprocess
import sys
import threading
import zipfile
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from plugin import settings
from plugin.core.state import state
from plugin.neko_plugin_cli.core.project import create_project
from plugin.neko_plugin_cli.templates.generator import PluginSpec
from plugin.server.application import plugin_project_commands as commands
from plugin.server.application import plugin_project_python_packages as packages
from plugin.server.application.plugins import operation_lock
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import authoring_project_store as store
from plugin.server.infrastructure import plugin_tool_runtime as tool_runtime
from plugin.server.infrastructure.mutation_auth import csrf_token, require_plugin_mutation_access
from plugin.server.routes.plugin_projects import router

ORIGIN = "http://127.0.0.1:48916"


def fake_runtime(python, uv, env, *, packaged=True):
    """prepare_tool_runtime stand-in returning a fixed runtime."""
    runtime = tool_runtime.ToolRuntime(python, uv, env, None, packaged)
    return lambda **_kwargs: runtime


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: tmp_path / "state" / "plugins")
    monkeypatch.setattr(operation_lock, "_operation_file_lock_path", lambda: tmp_path / "operation.lock")
    monkeypatch.setattr(state, "plugins", {})
    monkeypatch.setattr(state, "plugin_hosts", {})
    for project_id in list(commands._busy):
        commands.release_project(project_id)
    packages._tasks.clear()
    packages._latest.clear()
    packages._workers.clear()
    # Set by an offline pip fallback; it changes the installer the page shows.
    monkeypatch.setattr(packages, "_source_uv_unavailable", False)
    yield
    for project_id in list(commands._busy):
        commands.release_project(project_id)


@pytest.fixture
def record(tmp_path):
    directory = tmp_path / "package_demo"
    create_project(PluginSpec("package_demo", quick_start=True), directory, repo_root=None)
    return store.add_record(directory)


@pytest.fixture
def app():
    result = FastAPI()
    result.include_router(router)
    result.dependency_overrides[require_plugin_mutation_access] = lambda: None
    return result


def client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url=ORIGIN, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_token()},
    )


async def finish(task):
    worker = packages._workers.get(task["task_id"])
    if worker is not None:
        await worker
    return packages.read_task(task["project_id"], task["task_id"])


@pytest.mark.asyncio
async def test_routes_read_save_revision_and_check(app, record):
    base = f"/plugin-projects/{record.project_id}/python-packages"
    async with client(app) as http:
        response = await http.get(base)
        assert response.status_code == 200, response.text
        initial = response.json()
        assert initial["requirements"] == []
        assert initial["task"] is None
        response = await http.put(base + "/requirements", json={
            "requirements": ["httpx>=0.27"], "revision": initial["revision"],
        })
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["requirements"][0]["status"] == "missing"
        stale = await http.put(base + "/requirements", json={
            "requirements": [], "revision": initial["revision"],
        })
        assert stale.status_code == 409
        response = await http.post(base + "/tasks", json={
            "operation": "check", "revision": saved["revision"],
        })
        assert response.status_code == 202, response.text
        task = await finish(response.json())
        assert task["status"] == "succeeded", task
        assert set(task["result"]) == {"after", "changes"}
        assert set(task["result"]["after"]) == {"revision", "installed", "issues", "check_issues"}
        assert task["result"]["after"]["issues"]
        snapshot = (await http.get(base)).json()
        assert snapshot["task"]["task_id"] == task["task_id"]
        assert snapshot["operation"] is None


@pytest.mark.asyncio
async def test_tasks_revision_and_running_fences(app, record, monkeypatch):
    snapshot = packages.read_packages(record.project_id)
    with pytest.raises(ServerDomainError) as error:
        await packages.start_task(record.project_id, "sync", "stale")
    assert error.value.status_code == 409
    assert commands.project_operation_name(record.project_id) is None
    monkeypatch.setattr(state, "plugins", {"package_demo": {
        "project_id": record.project_id, "source_dir": str(record.source_dir), "source": "project",
    }})
    monkeypatch.setattr(state, "plugin_hosts", {"package_demo": SimpleNamespace(is_alive=lambda: True)})
    with pytest.raises(ServerDomainError) as error:
        await packages.start_task(record.project_id, "sync", snapshot["revision"])
    assert error.value.code == "PYTHON_PACKAGES_RUNNING"
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_sync_uses_injected_tools_and_shared_transaction(record, monkeypatch):
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["httpx"], before["revision"])
    seen = []
    monkeypatch.setattr(packages, "source_repo_root", lambda: None)
    monkeypatch.setattr(packages, "prepare_tool_runtime", fake_runtime("managed-python", "managed-uv", {}))

    def sync(directory, **kwargs):
        seen.append((directory, kwargs))
        return 0

    monkeypatch.setattr(packages, "sync_vendor", sync)
    from plugin.server.application.plugins.registry_service import PluginRegistryService
    async def refresh(_self, _plugin_id):
        return {}
    monkeypatch.setattr(PluginRegistryService, "refresh_plugin", refresh)
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    result = await finish(task)
    assert result["status"] == "succeeded", result
    assert seen[0][1]["python"] == "managed-python"
    assert seen[0][1]["project_root"] is None
    assert seen[0][1]["clean"] is True
    assert seen[0][1]["allow_pip_fallback"] is False
    assert result["result"]["changes"] == []


@pytest.mark.asyncio
async def test_busy_save_precheck_remove_and_runtime_fences(record, monkeypatch):
    from plugin.server.application import plugin_projects

    snapshot = packages.read_packages(record.project_id)
    commands.claim_project(record.project_id, "python-packages-sync")
    monkeypatch.setattr(state, "plugins", {"package_demo": {"project_id": record.project_id}})
    for operation in (
        lambda: packages.save_requirements(record.project_id, [], snapshot["revision"]),
        lambda: commands.require_plugin_project_available("package_demo"),
    ):
        with pytest.raises(ServerDomainError) as error:
            operation()
        assert error.value.code == "PLUGIN_OPERATION_BUSY"
    with pytest.raises(ServerDomainError) as error:
        await plugin_projects.remove_project(record.project_id)
    assert error.value.code == "PLUGIN_OPERATION_BUSY"
    with pytest.raises(ServerDomainError) as error:
        await plugin_projects.precheck_project(record.project_id)
    assert error.value.code == "PLUGIN_OPERATION_BUSY"


@pytest.mark.asyncio
async def test_cancel_holds_lease_until_worker_exits(app, record, monkeypatch):
    ready = threading.Event()
    exited = threading.Event()
    def execute(task):
        ready.set()
        task.cancel_event.wait(5)
        exited.set()
        packages._check_stop(task)
    monkeypatch.setattr(packages, "_execute", execute)
    snapshot = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "sync", snapshot["revision"])
    assert await asyncio.to_thread(ready.wait, 3)
    assert commands.project_operation_name(record.project_id) == "python-packages-sync"
    base = f"/plugin-projects/{record.project_id}/python-packages/tasks/{task['task_id']}"
    async with client(app) as http:
        wrong_project = f"/plugin-projects/missing/python-packages/tasks/{task['task_id']}"
        assert (await http.get(wrong_project)).status_code == 404
        assert (await http.post(wrong_project + "/cancel")).status_code == 404
        response = await http.get(base)
        assert response.status_code == 200, response.text
        assert response.json()["task_id"] == task["task_id"]
        response = await http.post(base + "/cancel")
        assert response.status_code == 200, response.text
    result = await finish(task)
    assert result["status"] == "canceled"
    assert exited.is_set()
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_shutdown_before_worker_runs_releases_lease(record):
    snapshot = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "check", snapshot["revision"])
    await packages.shutdown_tasks()
    assert packages.read_task(record.project_id, task["task_id"])["status"] == "canceled"
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_mutation_guard_and_project_identity(app, record):
    app.dependency_overrides.pop(require_plugin_mutation_access)
    base = f"/plugin-projects/{record.project_id}/python-packages"
    async with client(app) as http:
        initial = (await http.get(base)).json()
        response = await http.put(base + "/requirements", json={
            "requirements": [], "revision": initial["revision"]
        }, headers={"Origin": "https://untrusted.invalid"})
        assert response.status_code == 403
        response = await http.get("/plugin-projects/missing/python-packages")
        assert response.status_code == 404


@pytest.mark.asyncio
async def test_task_identity_cannot_cross_projects(record, tmp_path):
    snapshot = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "check", snapshot["revision"])
    await finish(task)
    other = tmp_path / "another_demo"
    create_project(PluginSpec("another_demo", quick_start=True), other, repo_root=None)
    another = store.add_record(other)
    with pytest.raises(ServerDomainError) as error:
        packages.read_task(another.project_id, task["task_id"])
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_offline_wheel_install_through_task_and_cleanup(record, tmp_path, monkeypatch):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("offline wheel integration requires uv")
    wheel = tmp_path / "workbench_demo-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("workbench_demo/__init__.py", "VALUE = 'installed-from-wheel'\n")
        archive.writestr("workbench_demo-1.0.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: workbench-demo\nVersion: 1.0.0\n")
        archive.writestr("workbench_demo-1.0.0.dist-info/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr("workbench_demo-1.0.0.dist-info/RECORD", "")
    pyproject = record.source_dir / "pyproject.toml"
    pyproject.write_text(f'[project]\nname="package_demo"\nversion="0.1.0"\ndependencies=["workbench-demo @ {wheel.as_uri()}"]\n')
    # The runtime's environment replaces the inherited one for installer children.
    monkeypatch.setattr(packages, "prepare_tool_runtime", fake_runtime(
        sys.executable, uv, {**tool_runtime.tool_runtime_env(root=tmp_path / "tools"), "UV_OFFLINE": "1"},
    ))
    from plugin.server.application.plugins.registry_service import PluginRegistryService
    async def refresh(_self, _plugin_id):
        return {}
    monkeypatch.setattr(PluginRegistryService, "refresh_plugin", refresh)
    before = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    result = await finish(task)
    assert result["status"] == "succeeded", result
    assert result["result"]["changes"] == [{"name": "workbench-demo", "before": None, "after": "1.0.0"}]
    imported = await asyncio.to_thread(subprocess.run, [
        sys.executable, "-c", f"import sys; sys.path.insert(0, {str(record.source_dir / 'vendor')!r}); import workbench_demo; print(workbench_demo.VALUE)",
    ], capture_output=True, text=True, check=True)
    assert imported.stdout.strip() == "installed-from-wheel"
    # Removing the final dependency must clean vendor without preparing any tool.
    before = packages.save_requirements(record.project_id, [], packages.read_packages(record.project_id)["revision"])
    def no_tools(**_kwargs):
        raise AssertionError("An empty dependency sync should need no installer")
    monkeypatch.setattr(packages, "prepare_tool_runtime", no_tools)
    result = await finish(await packages.start_task(record.project_id, "sync", before["revision"]))
    assert result["status"] == "succeeded", result
    assert packages.read_packages(record.project_id)["installed"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "shutdown"])
async def test_real_child_is_terminated_and_credentials_are_redacted(record, monkeypatch, stop):
    def execute(task):
        packages._command(task, [
            sys.executable, "-u", "-c",
            "import time; print('https://private:secret@index.example/simple', flush=True); time.sleep(60)",
        ], label="test installer")
        return {}
    monkeypatch.setattr(packages, "_execute", execute)
    before = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    for _ in range(100):
        current = packages.read_task(record.project_id, task["task_id"])
        if any("index.example" in line for line in current["log"]):
            break
        await asyncio.sleep(0.01)
    else:
        await packages.shutdown_tasks()
        pytest.fail("Installer did not produce its first log line")
    process = packages._tasks[task["task_id"]].process
    assert process is not None
    if stop == "cancel":
        await packages.cancel_task(record.project_id, task["task_id"])
        result = await finish(task)
    else:
        await packages.shutdown_tasks()
        result = packages.read_task(record.project_id, task["task_id"])
    assert result["status"] == "canceled", result
    assert process.poll() is not None
    assert all("private:secret" not in line for line in result["log"])
    assert any("[redacted]@index.example" in line for line in result["log"])
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_request_cancellation_during_preparation_releases_lease(record, monkeypatch):
    before = packages.read_packages(record.project_id)
    entered = threading.Event()
    unblock = threading.Event()
    original = packages.inspect_python_packages
    def blocked(directory):
        entered.set()
        assert unblock.wait(5)
        return original(directory)
    monkeypatch.setattr(packages, "inspect_python_packages", blocked)
    request = asyncio.create_task(packages.start_task(record.project_id, "check", before["revision"]))
    assert await asyncio.to_thread(entered.wait, 3)
    request.cancel()
    unblock.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert commands.project_operation_name(record.project_id) is None
    assert packages._workers == {}


@pytest.mark.asyncio
async def test_cancel_after_vendor_commit_still_refreshes_actual_state(record, monkeypatch):
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["commit-demo"], before["revision"])
    monkeypatch.setattr(packages, "prepare_tool_runtime", fake_runtime(sys.executable, "uv", {}))
    def sync(directory, **kwargs):
        metadata = directory / "vendor" / "commit_demo-1.0.dist-info"
        metadata.mkdir(parents=True)
        (metadata / "METADATA").write_text("Name: commit-demo\nVersion: 1.0\n")
        packages._tasks[packages._latest[record.project_id]].cancel_event.set()
        return 0
    monkeypatch.setattr(packages, "sync_vendor", sync)
    from plugin.server.application.plugins.registry_service import PluginRegistryService
    refreshed = []
    async def refresh(_self, plugin_id):
        refreshed.append(plugin_id)
        return {}
    monkeypatch.setattr(PluginRegistryService, "refresh_plugin", refresh)
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    result = await finish(task)
    assert result["status"] == "canceled"
    assert result["result"]["changes"] == [{"name": "commit-demo", "before": None, "after": "1.0"}]
    assert refreshed == ["package_demo"]
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "deadline"])
async def test_task_queued_for_host_process_creation_retires_without_spawning(record, monkeypatch, stop):
    from utils import process_creation

    creation_lock = threading.Lock()
    creation_lock.acquire()
    monkeypatch.setattr(process_creation, "_creation_lock", creation_lock)
    entered = threading.Event()
    attempted = []
    original_start = packages.start_cli

    def start(*args, **kwargs):
        entered.set()
        return original_start(*args, **kwargs)

    def forbidden_spawn(*args, **kwargs):
        attempted.append(args)
        raise AssertionError("A retired creation request must not allocate a process")

    def execute(task):
        packages._command(task, [sys.executable, "-c", "pass"], label="Queued installer")
        return {}

    monkeypatch.setattr(packages, "start_cli", start)
    monkeypatch.setattr(packages, "_execute", execute)
    monkeypatch.setattr(process_creation.subprocess, "Popen", forbidden_spawn)
    if stop == "deadline":
        monkeypatch.setattr(packages, "env_seconds", lambda *args: 0.2)
    before = packages.read_packages(record.project_id)
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        if stop == "cancel":
            await packages.cancel_task(record.project_id, task["task_id"])
        # The worker must retire while the host's creation lock is still held.
        result = await asyncio.wait_for(finish(task), timeout=3)
        assert result["status"] == ("canceled" if stop == "cancel" else "failed"), result
        if stop == "deadline":
            assert "time budget" in result["message"]
        assert attempted == []
        assert commands.project_operation_name(record.project_id) is None
    finally:
        creation_lock.release()
        await packages.shutdown_tasks()


@pytest.mark.asyncio
async def test_cancel_during_os_spawn_reaps_process_and_closes_output(record, monkeypatch):
    original_start = packages.start_cli
    processes = []
    def start(*args, **kwargs):
        process = original_start(*args, **kwargs)
        processes.append(process)
        kwargs["cancel_event"].set()
        return process
    def execute(task):
        packages._command(task, [sys.executable, "-c", "import time; time.sleep(60)"], label="Installer")
        return {}
    monkeypatch.setattr(packages, "start_cli", start)
    monkeypatch.setattr(packages, "_execute", execute)
    before = packages.read_packages(record.project_id)
    result = await finish(await packages.start_task(record.project_id, "sync", before["revision"]))
    assert result["status"] == "canceled"
    assert len(processes) == 1
    assert processes[0].poll() is not None
    assert processes[0].stdout.closed
    assert packages._tasks[result["task_id"]].process is None
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_tool_setup_lock_obeys_task_budget_and_releases_project(record, monkeypatch, tmp_path):
    root = tmp_path / "shared-tools"
    root.mkdir()
    monkeypatch.setattr(tool_runtime, "_is_packaged", lambda: True)
    monkeypatch.setattr(tool_runtime, "tools_root", lambda: root)
    monkeypatch.setattr(tool_runtime, "_known_tools_root", lambda: root)
    monkeypatch.setattr(packages, "env_seconds", lambda *args: 0.3)
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["httpx"], before["revision"])
    # Another preparation in this process holds the layer's flight for the
    # whole budget (an isolated lock), and nothing may be downloaded.
    flight = threading.Lock()
    monkeypatch.setattr(tool_runtime, "_flight", flight)
    monkeypatch.setattr(
        tool_runtime, "_prepare_in_flight", lambda *args, **kwargs: pytest.fail("must not prepare")
    )
    with flight:
        task = await packages.start_task(record.project_id, "sync", before["revision"])
        try:
            result = await asyncio.wait_for(finish(task), timeout=5)
            assert result["status"] == "failed", result
            assert result["error_code"] == "timeout"
            assert "time budget" in result["message"]
            assert result["tool_progress"] is None
            assert commands.project_operation_name(record.project_id) is None
            assert not (record.source_dir / "vendor").exists()
        finally:
            await packages.shutdown_tasks()


@pytest.mark.asyncio
async def test_tool_progress_is_reported_and_cancel_stops_preparation(record, monkeypatch):
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["httpx"], before["revision"])
    seen = threading.Event()
    snapshots = []

    def prepare(*, cancel, deadline, progress):
        progress(tool_runtime.ProgressEvent("downloading_uv", 10, 100))
        snapshots.append(packages._snapshot(packages._tasks[packages._latest[record.project_id]]))
        progress(tool_runtime.ProgressEvent("checking_uv"))
        seen.set()
        cancel.wait(5)
        raise tool_runtime.ToolRuntimeError("canceled", "Plugin tool preparation was canceled")

    monkeypatch.setattr(packages, "prepare_tool_runtime", prepare)
    monkeypatch.setattr(packages, "sync_vendor", lambda *args, **kwargs: pytest.fail("must not install"))
    task = await packages.start_task(record.project_id, "sync", before["revision"])
    assert await asyncio.to_thread(seen.wait, 5)
    current = packages.read_task(record.project_id, task["task_id"])
    assert current["tool_progress"] == {"phase": "checking_uv", "downloaded_bytes": None, "total_bytes": None}
    assert snapshots[0]["tool_progress"] == {"phase": "downloading_uv", "downloaded_bytes": 10, "total_bytes": 100}
    await packages.cancel_task(record.project_id, task["task_id"])
    result = await finish(task)
    assert result["status"] == "canceled", result
    assert result["error_code"] is None
    assert result["tool_progress"] is None
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["download_failed", "checksum_mismatch", "python_install_failed"])
async def test_tool_preparation_failure_reports_its_code(record, monkeypatch, code):
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["httpx"], before["revision"])

    def prepare(**_kwargs):
        raise tool_runtime.ToolRuntimeError(code, "uv https://user:secret@mirror.example/simple failed")

    monkeypatch.setattr(packages, "prepare_tool_runtime", prepare)
    # Packaged: a source run with pip would fall back to it instead (see the
    # offline tests below), whatever the test interpreter has installed.
    monkeypatch.setattr(packages, "read_tool_runtime_status", _status(True))
    monkeypatch.setattr(packages, "sync_vendor", lambda *_args, **_kwargs: pytest.fail("must not install"))
    result = await finish(await packages.start_task(record.project_id, "sync", before["revision"]))
    assert result["status"] == "failed"
    assert result["error_code"] == code
    assert "secret" not in result["message"] and "secret" not in "\n".join(result["log"])


def test_environment_follows_the_shared_tool_status(record, monkeypatch):
    status = tool_runtime.RuntimeStatus(
        "preparing", True, "0.13.6", progress=tool_runtime.ProgressEvent("installing_python"),
    )
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: status)
    environment = packages.read_packages(record.project_id)["environment"]
    assert environment["packaged"] is True and environment["can_sync"] is True
    assert environment["installer"] == "uv"
    assert environment["tools"]["state"] == "preparing"
    assert environment["tools"]["progress"]["phase"] == "installing_python"
    unsupported = tool_runtime.RuntimeStatus(
        "unsupported", True, "0.13.6", error_code="unsupported_platform",
        error_detail="GET https://user:secret@mirror.example/uv failed",
    )
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: unsupported)
    environment = packages.read_packages(record.project_id)["environment"]
    # Retryable: the layer also says unsupported after one failed attempt.
    assert environment["can_sync"] is True and environment["tools"]["state"] == "unsupported"
    assert "secret" not in environment["tools"]["error_detail"]
    source = tool_runtime.RuntimeStatus("source", False, "0.13.6", python=sys.executable, uv=None)
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: source)
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: None)
    environment = packages.read_packages(record.project_id)["environment"]
    # Without uv or pip, a source run still gets the pinned uv downloaded.
    assert environment["installer"] == "uv" and environment["can_sync"] is True
    assert environment["reason"] is None


@pytest.mark.parametrize("has_pip", [True, False])
def test_a_source_run_without_uv_shows_the_uv_it_will_download(record, monkeypatch, has_pip):
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: tool_runtime.RuntimeStatus(
        "source", False, "0.13.6", python=sys.executable, uv=None))
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: object() if has_pip else None)
    environment = packages.read_packages(record.project_id)["environment"]
    # Not the host's pip: the sync prepares uv first and installs with it.
    assert environment["installer"] == "uv" and environment["can_sync"] is True


@pytest.mark.parametrize("code", ["canceled", "timeout"])
def test_a_canceled_preparation_changes_no_installer_shown(record, monkeypatch, code):
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: tool_runtime.RuntimeStatus(
        "source", False, "0.13.6", python=sys.executable, uv=None))
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(packages, "prepare_tool_runtime", _failing_prepare(code))
    task = packages._Task("stopped", record.project_id, "sync", record.source_dir, "package_demo", {})
    with pytest.raises(tool_runtime.ToolRuntimeError):
        packages._installer_options(task)
    assert packages.read_packages(record.project_id)["environment"]["installer"] == "uv"


def test_a_failed_download_without_pip_stays_retryable(record, monkeypatch):
    # Straight from a fresh start: no earlier pip fallback set anything.
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: tool_runtime.RuntimeStatus(
        "source", False, "0.13.6", python=sys.executable, uv=None))
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(packages, "prepare_tool_runtime", _failing_prepare("download_failed"))
    task = packages._Task("offline", record.project_id, "sync", record.source_dir, "package_demo", {})
    with pytest.raises(tool_runtime.ToolRuntimeError):
        packages._installer_options(task)
    # The next sync downloads uv again: once back online it succeeds.
    environment = packages.read_packages(record.project_id)["environment"]
    assert environment["installer"] == "uv" and environment["can_sync"] is True
    assert environment["reason"] is None
    monkeypatch.setattr(packages, "prepare_tool_runtime", lambda **_kwargs: tool_runtime.ToolRuntime(
        sys.executable, "/cache/uv", {}, None, False))
    assert packages._installer_options(task)["uv_executable"] == "/cache/uv"


def test_the_installer_shown_follows_the_offline_pip_fallback(record, monkeypatch):
    no_uv = tool_runtime.RuntimeStatus("source", False, "0.13.6", python=sys.executable, uv=None)
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: no_uv)
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: object() if name == "pip" else None)
    monkeypatch.setattr(packages, "prepare_tool_runtime", _failing_prepare("download_failed"))
    task = packages._Task("offline", record.project_id, "sync", record.source_dir, "package_demo", {})
    assert packages._installer_options(task)["uv_executable"] is None
    assert packages.read_packages(record.project_id)["environment"]["installer"] == "pip"

    # Without pip either, a sync can only try the download again.
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: None)
    environment = packages.read_packages(record.project_id)["environment"]
    assert environment["installer"] == "uv" and environment["can_sync"] is True
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: object() if name == "pip" else None)

    # A uv on PATH too old for the layer is what the fallback installs with.
    old_uv = dataclasses.replace(no_uv, uv="/usr/bin/uv")
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: old_uv)
    assert packages.read_packages(record.project_id)["environment"]["installer"] == "uv"

    # Once the layer provides uv again, so does the page.
    monkeypatch.setattr(packages, "read_tool_runtime_status", lambda: no_uv)
    monkeypatch.setattr(packages, "prepare_tool_runtime", lambda **_kwargs: tool_runtime.ToolRuntime(
        sys.executable, "/cache/uv", {}, None, False))
    packages._installer_options(task)
    assert packages.read_packages(record.project_id)["environment"]["installer"] == "uv"


@pytest.mark.asyncio
async def test_command_preserves_long_protocol_line_and_redacts_before_log_truncation(record):
    import time

    task = packages._Task("protocol", record.project_id, "check", record.source_dir, "package_demo", {})
    task.deadline = time.monotonic() + 10
    path = "p" * 700
    result = await asyncio.to_thread(packages._command, task, [
        sys.executable, "-c",
        "print('p'*700); print('x'*480+'https://user:'+'s'*120+'@index.example/simple')",
    ], label="protocol")
    assert result.stdout.splitlines()[0] == path
    assert "user:" not in "\n".join(task.log)
    assert "s" * 20 not in result.stdout
    assert "[redacted]@index.example" in result.stdout


@pytest.mark.asyncio
@pytest.mark.parametrize("continuous_output", [False, True])
async def test_command_finishes_after_parent_exits_with_inherited_stdout(record, tmp_path, continuous_output):
    import psutil
    import time

    pidfile = tmp_path / "helper.pid"
    # Written to a temporary name and renamed: the file only appears once the PID is complete.
    helper = (
        "import os,time,pathlib; p=pathlib.Path(" + repr(str(pidfile)) + "); "
        "t=p.with_suffix('.tmp'); t.write_text(str(os.getpid())); os.replace(t, p); time.sleep(30)"
    )
    if continuous_output:
        helper = helper.replace("time.sleep(30)", "\nwhile True: print('helper',flush=True); time.sleep(0.001)")
    parent = (
        "import subprocess,sys,time,pathlib; "
        "subprocess.Popen([sys.executable,'-c'," + repr(helper) + "]); "
        "p=pathlib.Path(" + repr(str(pidfile)) + "); "
        "\nwhile not p.exists(): time.sleep(0.01)\nprint('parent-done',flush=True)"
    )
    task = packages._Task("pipe", record.project_id, "check", record.source_dir, "package_demo", {})
    task.deadline = time.monotonic() + 5
    execution = asyncio.create_task(asyncio.to_thread(
        packages._command, task, [sys.executable, "-u", "-c", parent], label="inherited pipe",
    ))
    try:
        result = await asyncio.wait_for(asyncio.shield(execution), timeout=2)
        assert result.returncode == 0
        assert "parent-done" in result.stdout
        assert task.process is None
    finally:
        if pidfile.exists():
            try:
                child = psutil.Process(int(pidfile.read_text()))
                child.kill()
                child.wait(timeout=3)
            except (psutil.NoSuchProcess, psutil.TimeoutExpired):
                pass
        task.cancel_event.set()
        await asyncio.gather(execution, return_exceptions=True)


@pytest.mark.asyncio
async def test_sync_refuses_any_live_host_using_the_project_source(record, monkeypatch):
    monkeypatch.setattr(state, "plugins", {"previous_plugin_id": {
        "source_dir": str(record.source_dir),
    }})
    monkeypatch.setattr(state, "plugin_hosts", {"previous_plugin_id": SimpleNamespace(is_alive=lambda: True)})
    snapshot = packages.read_packages(record.project_id)
    assert snapshot["running"] is True
    with pytest.raises(ServerDomainError) as error:
        await packages.start_task(record.project_id, "sync", snapshot["revision"])
    assert error.value.code == "PYTHON_PACKAGES_RUNNING"
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_empty_sync_checks_revision_at_declaration_read_before_installing(record, monkeypatch):
    from plugin.neko_plugin_cli.core import vendor_sync
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    vendor = record.source_dir / "vendor"
    vendor.mkdir()
    (vendor / "manual.py").write_text("manual dependency")
    initial = packages.read_packages(record.project_id)
    attempts = []
    original_sync = packages.sync_vendor

    def changed_before_locked_read(directory, **kwargs):
        (directory / "pyproject.toml").write_text('[project]\ndependencies=["httpx"]\n')
        return original_sync(directory, **kwargs)

    def install(*args, **kwargs):
        attempts.append(args)
        return 0

    async def refresh(_self, _plugin_id):
        return {}

    monkeypatch.setattr(packages, "sync_vendor", changed_before_locked_read)
    monkeypatch.setattr(vendor_sync, "_install_to_vendor", install)
    monkeypatch.setattr(PluginRegistryService, "refresh_plugin", refresh)
    result = await finish(await packages.start_task(record.project_id, "sync", initial["revision"]))
    assert result["status"] == "failed", result
    assert attempts == []
    assert (vendor / "manual.py").read_text() == "manual dependency"
    assert commands.project_operation_name(record.project_id) is None


@pytest.mark.asyncio
async def test_command_omits_oversized_lines_without_exposing_credential_prefixes(record):
    import time

    task = packages._Task("large", record.project_id, "check", record.source_dir, "package_demo", {})
    task.deadline = time.monotonic() + 10
    result = await asyncio.to_thread(packages._command, task, [
        sys.executable, "-c", "print('https://secret-user:'+'s'*100000+'@index.example'); print('done')",
    ], label="large line")
    assert result.stdout.strip() == "done"
    assert "secret-user" not in "\n".join(task.log)
    assert "s" * 20 not in "\n".join(task.log)
    assert any("omitted" in line for line in task.log)


def test_incomplete_authentication_url_is_not_retained_at_pipe_cutoff():
    assert packages._redact("download https://user:secret", incomplete=True) == "download https://[redacted]"


def test_redaction_ignores_the_url_scheme_case():
    # URI schemes are case-insensitive; an upper-case one must not leak userinfo.
    assert packages._redact("GET HTTPS://user:secret@host/simple") == "GET HTTPS://[redacted]@host/simple"
    assert packages._redact("download Http://user:secret", incomplete=True) == "download Http://[redacted]"


def test_redaction_covers_an_unencoded_at_sign_in_the_password():
    assert packages._redact("GET https://bob:p@ss@mirror/simple x@y") == "GET https://[redacted]@mirror/simple x@y"


def test_installer_children_get_the_runtime_environment_only(record, monkeypatch, tmp_path):
    import os
    import time

    monkeypatch.setenv("UV_INDEX_URL", "https://inherited.example/simple")
    task = packages._Task("env", record.project_id, "sync", record.source_dir, "package_demo", {})
    task.deadline = time.monotonic() + 30
    probe = [sys.executable, "-c", "import os; print(os.environ.get('UV_INDEX_URL'), os.environ.get('PYTHONUNBUFFERED'))"]
    runtime_env = tool_runtime.tool_runtime_env(dict(os.environ), root=tmp_path / "tools")
    replaced = packages._command(task, probe, label="probe", env=runtime_env)
    assert replaced.stdout.split() == ["None", "1"]
    inherited = packages._command(task, probe, label="probe")
    assert inherited.stdout.split() == ["https://inherited.example/simple", "1"]


@pytest.mark.asyncio
async def test_packaged_install_keeps_the_users_index_but_preparation_does_not(record, monkeypatch, tmp_path):
    import os

    monkeypatch.setenv("UV_INDEX_URL", "https://mirror.example/simple")
    monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://extra.example/simple")
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://default.example/simple")
    monkeypatch.setenv("UV_INDEX", "named=https://named.example/simple")
    monkeypatch.setenv("UV_PYTHON_INSTALL_MIRROR", "https://python.example/")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "foreign-cache"))
    # What the shared layer hands its own preparation commands and the runtime.
    prepared_env = tool_runtime.tool_runtime_env(dict(os.environ), root=tmp_path / "tools")
    for name in ("UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_DEFAULT_INDEX", "UV_INDEX", "UV_PYTHON_INSTALL_MIRROR"):
        assert name not in prepared_env
    monkeypatch.setattr(packages, "prepare_tool_runtime", fake_runtime("managed-python", "managed-uv", prepared_env))
    seen = []
    monkeypatch.setattr(packages, "_command", lambda task, argv, *, label, env=None: seen.append(env))

    def sync(directory, **kwargs):
        kwargs["installer_runner"](["managed-uv", "pip", "install"], label="uv pip install")
        return 0

    monkeypatch.setattr(packages, "sync_vendor", sync)
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    async def refresh(_self, _plugin_id):
        return {}

    monkeypatch.setattr(PluginRegistryService, "refresh_plugin", refresh)
    monkeypatch.setattr(packages, "check_python_packages", lambda directory: {
        "revision": "r", "installed": [], "issues": [],
    })
    before = packages.read_packages(record.project_id)
    before = packages.save_requirements(record.project_id, ["httpx"], before["revision"])
    result = await finish(await packages.start_task(record.project_id, "sync", before["revision"]))
    assert result["status"] == "succeeded", result
    env = seen[0]
    assert env["UV_INDEX_URL"] == "https://mirror.example/simple"
    assert env["UV_EXTRA_INDEX_URL"] == "https://extra.example/simple"
    assert env["UV_DEFAULT_INDEX"] == "https://default.example/simple"
    assert env["UV_INDEX"] == "named=https://named.example/simple"
    # Everything else the layer dropped stays dropped, and its own settings stay.
    assert "UV_PYTHON_INSTALL_MIRROR" not in env and "UV_CACHE_DIR" not in env
    assert env["UV_PYTHON_INSTALL_DIR"] == prepared_env["UV_PYTHON_INSTALL_DIR"]


def _status(packaged: bool):
    status = dataclasses.replace(tool_runtime.read_tool_runtime_status(), packaged=packaged)
    return lambda: status


def _failing_prepare(code: str):
    def prepare(**_kwargs):
        raise tool_runtime.ToolRuntimeError(code, "https://user:secret@mirror.example/uv: offline")
    return prepare


def test_offline_source_run_installs_with_pip(record, monkeypatch):
    # From source, a missing uv is downloaded; offline, the host's pip still installs.
    monkeypatch.setattr(packages, "prepare_tool_runtime", _failing_prepare("download_failed"))
    monkeypatch.setattr(packages, "read_tool_runtime_status", _status(False))
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: object() if name == "pip" else None)
    task = packages._Task("offline", record.project_id, "sync", record.source_dir, "package_demo", {})
    options = packages._installer_options(task)
    assert options["python"] == sys.executable
    assert options["uv_executable"] is None
    assert options["allow_pip_fallback"] is True
    assert task.tool_progress is None
    assert any("download_failed" in line and "own installer" in line for line in task.log)
    assert all("secret" not in line for line in task.log)


@pytest.mark.parametrize(("code", "packaged", "has_pip"), [
    ("download_failed", True, True),  # a packaged build has no pip of its own
    ("download_failed", False, False),
    ("canceled", False, True),
    ("timeout", False, True),
])
def test_tool_failure_without_a_pip_fallback_still_fails(record, monkeypatch, code, packaged, has_pip):
    monkeypatch.setattr(packages, "prepare_tool_runtime", _failing_prepare(code))
    monkeypatch.setattr(packages, "read_tool_runtime_status", _status(packaged))
    monkeypatch.setattr(packages.importlib.util, "find_spec", lambda name: object() if has_pip else None)
    task = packages._Task("fails", record.project_id, "sync", record.source_dir, "package_demo", {})
    with pytest.raises(tool_runtime.ToolRuntimeError) as raised:
        packages._installer_options(task)
    assert raised.value.code == code


@pytest.mark.asyncio
async def test_task_leaves_the_default_executor_to_the_loop(record, monkeypatch):
    # Tool downloads run on the loop and use its default executor for file
    # operations; a task (or one waiting behind another's preparation) must
    # not hold those threads. With a single one, holding it would deadlock.
    from concurrent.futures import ThreadPoolExecutor

    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(executor)

    def execute(task):
        nested = asyncio.run_coroutine_threadsafe(asyncio.to_thread(lambda: "file operation"), loop)
        assert nested.result(timeout=3) == "file operation"
        return packages._task_result(task.before, task.before)

    monkeypatch.setattr(packages, "_execute", execute)
    try:
        snapshot = packages.read_packages(record.project_id)
        result = await finish(await packages.start_task(record.project_id, "check", snapshot["revision"]))
        assert result["status"] == "succeeded", result
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
