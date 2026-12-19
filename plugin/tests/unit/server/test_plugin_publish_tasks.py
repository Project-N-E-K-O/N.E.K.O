"""Background publish tasks: local gate, task lifecycle, routes."""

from __future__ import annotations

import asyncio
import io
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest
from fastapi import FastAPI

from plugin import settings
from plugin.core.state import state as runtime_state
from plugin.neko_plugin_cli.repo_state import RepoState
from plugin.server.application import plugin_project_commands as commands
from plugin.server.application import plugin_publish_tasks as tasks
from plugin.server.application.plugin_publish_status import LocalStatus
from plugin.server.application.plugin_tool_environment import (
    ToolEnvironment,
    ToolEnvironmentError,
)
from plugin.server.application.plugins import operation_lock
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure import authoring_project_store as store
from plugin.server.infrastructure.mutation_auth import csrf_token, require_plugin_mutation_access
from plugin.server.routes.plugin_projects import router

ORIGIN = "http://127.0.0.1:48916"


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path_factory):
    state_dir = tmp_path_factory.mktemp("state")
    monkeypatch.setattr(settings, "get_plugin_state_root", lambda: state_dir / "plugins")
    monkeypatch.setattr(
        operation_lock, "_operation_file_lock_path", lambda: state_dir / "operation.lock"
    )
    monkeypatch.setattr(runtime_state, "plugins", {})
    with tasks._lock:
        tasks._tasks.clear()
        tasks._active.clear()
        tasks._latest.clear()
        tasks._workers.clear()
    for project_id in list(commands._busy):
        commands.release_project(project_id)
    yield state_dir
    with tasks._lock:
        tasks._tasks.clear()
        tasks._active.clear()
        tasks._latest.clear()
        tasks._workers.clear()
    for project_id in list(commands._busy):
        commands.release_project(project_id)


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[require_plugin_mutation_access] = lambda: None
    return application


def client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_token()},
    )


_READY = dict(
    git_available=True,
    is_repository=True,
    tag="v0.1.0",
    origin_url="https://github.com/owner/repo.git",
    github_repository="owner/repo",
    branch="main",
    upstream="origin/main",
    head="a" * 40,
    head_pushed=True,
    worktree_clean=True,
    tag_exists=False,
    tag_at_head=None,
)
_REMOTE = {
    "rate_limited": False,
    "reachable": True,
    "visibility": "public",
    "verify": "success",
    "release": {"state": "missing", "missing_assets": [], 'workflow': 'unknown', 'ready': False},
    "tag": "missing",
}


def _ready_gate(
    monkeypatch, tmp_path, *, actions=None, remote=None,
    package_name="demo.neko-plugin", published_name="demo.neko-plugin", **state,
):
    """Stub the gate's inputs so a plain directory looks publishable."""
    monkeypatch.setattr(
        tasks,
        "tool_environment",
        lambda: ToolEnvironment(Path(sys.executable), tmp_path, {}),
    )
    local = LocalStatus(
        tmp_path,
        "demo",
        "0.1.0",
        RepoState(**{**_READY, **state}),
        {".github/workflows/release.yml": "CURRENT"} if actions is None else actions,
        package_name,
    )
    monkeypatch.setattr(tasks, "read_local_status", lambda _id: local)
    monkeypatch.setattr(tasks, "published_package_name", lambda _local: published_name)
    reads = []

    async def read_remote(*args, fresh=False):
        reads.append((args, fresh))
        return {**_REMOTE, **(remote or {})}

    monkeypatch.setattr(tasks, "read_remote_github", read_remote)
    return reads


def _scripted_process(lines, returncode=0):
    class FakePopen:
        calls: list[list[str]] = []

        def __init__(self, argv, **_kwargs):
            FakePopen.calls.append(list(argv))
            self.argv = argv
            self.pid = 0
            self.returncode = None
            self.stdout = io.StringIO("\n".join(lines) + "\n")
            self._returncode = returncode

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = self._returncode
            return self.returncode

    return FakePopen


def _blocking_process():
    class FakePopen:
        def __init__(self, argv, **_kwargs):
            self.argv = argv
            self.pid = 0
            self.returncode = None
            self.terminated = False
            self._stop = threading.Event()
            self.stdout = self

        def __iter__(self):
            return self

        def __next__(self):
            if self._stop.wait(10):
                raise StopIteration
            raise RuntimeError("test process was never terminated")

        def readline(self, size=-1):
            if self._stop.wait(10):
                return ""
            raise RuntimeError("test process was never terminated")

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            self._stop.set()

        def kill(self):
            self.terminate()

        def wait(self, timeout=None):
            self._stop.wait(timeout if timeout is not None else 10)
            return self.returncode

    return FakePopen


@pytest.fixture
def no_psutil(monkeypatch):
    """Scoped to this module: the fakes report pid 0, which no real psutil may see."""

    def missing(pid):
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(
        commands, "psutil", SimpleNamespace(Process=missing, Error=psutil.Error)
    )


async def _wait_terminal(project_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    snapshot: dict = {}
    while time.monotonic() < deadline:
        snapshot = tasks.latest_publish_task(project_id)
        if snapshot["status"] in {"succeeded", "failed", "canceled"}:
            return snapshot
        await asyncio.sleep(0.02)
    raise AssertionError(f"task did not finish: {snapshot}")


async def test_canceling_the_worker_before_stream_start_prevents_cli_spawn(tmp_path, monkeypatch):
    task = tasks._Task("delayed", "delayed-project", "github")
    gate = tasks._Gate(
        ToolEnvironment(Path(sys.executable), tmp_path, {}),
        tmp_path, "demo", "owner/repo", "a" * 40, "v0.1.0", "demo.neko-plugin",
    )
    entered, release = threading.Event(), threading.Event()
    terminated = asyncio.Event()
    loop = asyncio.get_running_loop()
    original = tasks._stream
    original_terminate = tasks._terminate
    process = _scripted_process(["must not run"])
    monkeypatch.setattr(tasks.subprocess, "Popen", process)

    def delayed(*args):
        entered.set()
        release.wait(10)
        return original(*args)

    def terminate(task):
        original_terminate(task)
        loop.call_soon_threadsafe(terminated.set)

    monkeypatch.setattr(tasks, "_stream", delayed)
    monkeypatch.setattr(tasks, "_terminate", terminate)
    commands.claim_project(task.project_id, "publish")
    worker = asyncio.create_task(tasks._run_task(task, ["ignored"], gate, 30))
    assert await asyncio.to_thread(entered.wait, 5)
    worker.cancel()
    await asyncio.wait_for(terminated.wait(), 5)
    assert task.cancel_requested
    assert task.project_id in commands._busy
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert process.calls == []
    assert task.status == "canceled"
    assert task.project_id not in commands._busy


async def test_publish_needs_the_plugin_tool_environment(app, tmp_path, monkeypatch):
    record = store.add_record(tmp_path)
    def _unavailable():
        raise ToolEnvironmentError("prepare the plugin tool environment first")

    monkeypatch.setattr(tasks, "tool_environment", _unavailable)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "PUBLISH_UNAVAILABLE"


async def test_publish_refuses_a_project_that_fails_the_local_gate(app, tmp_path, monkeypatch):
    record = store.add_record(tmp_path / "no-git-here")
    _ready_gate(monkeypatch, tmp_path, is_repository=False, github_repository=None)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "PUBLISH_NOT_READY"
    assert "git repository" in detail["message"]


async def test_publish_runs_the_cli_and_tracks_the_task(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    fake = _scripted_process(
        [
            "[1/4] syncing",
            "[OK] GitHub Release ready: https://github.com/owner/repo/releases/tag/v0.1.0",
            "[OK] Market published v0.1.0",
        ]
    )
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)
    async with client(app) as http:
        started = await http.post(
            f"/plugin-projects/{record.project_id}/publish",
            json={"mode": "github_and_market"},
        )
        assert started.status_code == 202, started.text
        payload = started.json()
        assert payload["status"] == "queued"
        assert payload["mode"] == "github_and_market"
        finished = await _wait_terminal(record.project_id)
        latest = await http.get(f"/plugin-projects/{record.project_id}/publish-task")
    assert latest.status_code == 200
    assert latest.json()["task_id"] == finished["task_id"]
    assert finished["status"] == "succeeded"
    assert finished["release_url"] == "https://github.com/owner/repo/releases/tag/v0.1.0"
    assert "[OK] Market published v0.1.0" in finished["log"]
    argv = fake.calls[0]
    assert argv[1:4] == ["-m", "plugin.neko_plugin_cli.cli", "publish"]
    assert str(record.source_dir) in argv
    assert "market" not in argv[4:]


async def test_publish_failure_reports_the_last_fail_line(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tasks.subprocess,
        "Popen",
        _scripted_process(
            ["[1/4] syncing", "[FAIL] release checks did not pass / 发布检查未通过"],
            returncode=1,
        ),
    )
    async with client(app) as http:
        await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
    finished = await _wait_terminal(record.project_id)
    assert finished["status"] == "failed"
    assert finished["message"] == "[FAIL] release checks did not pass / 发布检查未通过"
    assert finished["release_url"] == ""


async def test_second_publish_while_one_is_active_is_refused(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    fake = _blocking_process()
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)
    async with client(app) as http:
        first = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
        assert first.status_code == 202
        second = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
        assert second.status_code == 409
        assert second.json()["detail"]["code"] == "PUBLISH_TASK_ACTIVE"
        cancel = await http.post(
            f"/plugin-projects/{record.project_id}/publish-task/"
            f"{first.json()['task_id']}/cancel"
        )
    assert cancel.status_code == 200
    finished = await _wait_terminal(record.project_id)
    assert finished["status"] == "canceled"


async def test_market_notify_verifies_the_release_before_asking(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    fake = _scripted_process(["[OK] Market published v0.1.0"])
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)

    async def remote_missing(*_args, fresh=False):
        return {
            **_REMOTE,
            "release": {"state": "missing", "missing_assets": [], 'workflow': 'unknown', 'ready': False},
        }

    monkeypatch.setattr(tasks, "read_remote_github", remote_missing)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"}
        )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "PUBLISH_NOT_READY"
    assert fake.calls == []

    async def remote_published(*_args, fresh=False):
        return {
            **_REMOTE,
            "release": {"state": "published", "missing_assets": [], 'workflow': 'success', 'ready': True},
            "tag": "at_head",
        }

    monkeypatch.setattr(tasks, "read_remote_github", remote_published)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"}
        )
        assert response.status_code == 202
    finished = await _wait_terminal(record.project_id)
    assert finished["status"] == "succeeded"
    assert fake.calls[0][-4:] == [
        "market",
        "https://github.com/owner/repo/releases/tag/v0.1.0",
        "--market-wait",
        "1800",
    ]


@pytest.mark.parametrize(
    ("lines", "returncode", "status", "market_status", "candidate", "request_id"),
    [
        (["[OK] GitHub Release ready", "[MARKET] status=published"], 0, "succeeded", "published", None, None),
        (["[MARKET] status=pending_review candidate=17"], 0, "succeeded", "pending_review", 17, None),
        (["[MARKET] status=pending_review candidate=7"], 0, "succeeded", "pending_review", 7, None),
        (["[MARKET] status=verifying request=12"], 0, "succeeded", "verifying", None, 12),
        (["[MARKET] status=rejected candidate=9"], 1, "failed", "rejected", 9, None),
        (["[OK] GitHub Release ready: https://github.com/owner/repo/releases/tag/v0.1.0", "[MARKET] status=rejected candidate=9"], 1, "failed", "rejected", 9, None),
        (["[OK] done"], 0, "succeeded", None, None, None),
    ],
)
async def test_the_task_reports_the_market_status_line(
    app, tmp_path, monkeypatch, no_psutil, lines, returncode, status, market_status, candidate, request_id
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(tasks.subprocess, "Popen", _scripted_process(lines, returncode))
    async with client(app) as http:
        await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github_and_market"}
        )
        await _wait_terminal(record.project_id)
        latest = (await http.get(f"/plugin-projects/{record.project_id}/publish-task")).json()
    assert latest["status"] == status
    assert latest["market_status"] == market_status
    assert latest["market_candidate_id"] == candidate
    assert latest["market_request_id"] == request_id
    if any("https://github.com/owner/repo/releases/tag/v0.1.0" in line for line in lines):
        assert latest["release_url"] == "https://github.com/owner/repo/releases/tag/v0.1.0"
    if returncode:
        # A rejection keeps the existing failure message; there is no [FAIL] line here.
        assert latest["message"] == "publish exited with code 1"


async def test_a_running_task_has_no_market_status_yet(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(tasks.subprocess, "Popen", _blocking_process())
    async with client(app) as http:
        started = (
            await http.post(f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"})
        ).json()
        assert started["market_status"] is None
        assert started["market_candidate_id"] is None
        await http.post(
            f"/plugin-projects/{record.project_id}/publish-task/{started['task_id']}/cancel"
        )
    await _wait_terminal(record.project_id)


async def test_publish_status_route_rejects_an_unknown_mode(app, tmp_path):
    record = store.add_record(tmp_path)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "delete_everything"}
        )
    assert response.status_code == 422


async def test_publish_times_out_and_terminates_the_cli(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setenv("NEKO_PLUGIN_PUBLISH_BUDGET", "1")
    fake = _blocking_process()
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)
    async with client(app) as http:
        started = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
    assert started.status_code == 202
    finished = await _wait_terminal(record.project_id)
    assert finished["status"] == "failed"
    assert "timed out" in finished["message"]


async def test_task_lookup_for_a_project_that_never_published(app, tmp_path):
    record = store.add_record(tmp_path)
    async with client(app) as http:
        response = await http.get(f"/plugin-projects/{record.project_id}/publish-task")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PUBLISH_TASK_NOT_FOUND"



@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (
            {"worktree_clean": False, "dirty_paths": ("helper.py", "notes.txt")},
            "uncommitted changes: helper.py, notes.txt",
        ),
        ({"upstream": None, "head_pushed": None}, "branch main has no upstream; run git push -u origin HEAD"),
        (
            {"branch": None, "upstream": None, "detached": True, "head_pushed": None},
            "HEAD is detached",
        ),
        ({"upstream": "fork/main", "head_pushed": False}, "tracks fork/main, which is not on origin"),
        # HEAD stands for the branch: its name is never typed, so it needs no
        # quoting, and a leading + cannot read as force.
        ({"branch": "feat;$(x)", "upstream": None, "head_pushed": None}, "run git push -u origin HEAD"),
        ({"branch": "+main", "upstream": None, "head_pushed": None}, "run git push -u origin HEAD"),
        ({"head_pushed": False}, "HEAD is not pushed to origin/main; run git push origin HEAD"),
        # A bare git push is refused for a differently named upstream (push.default=simple).
        (
            {"branch": "feat", "upstream": "origin/main", "head_pushed": False},
            "HEAD is not pushed to origin/main; run git push origin HEAD:refs/heads/main",
        ),
        ({"tag_exists": True, "tag_at_head": False}, "tag v0.1.0 already points at another commit"),
    ],
)
def test_the_gate_names_what_publish_github_would_refuse(monkeypatch, tmp_path, state, expected):
    _ready_gate(monkeypatch, tmp_path, **state)
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github")
    assert caught.value.code == "PUBLISH_NOT_READY"
    assert expected in caught.value.message


def test_the_gate_says_how_to_write_a_package_name_it_cannot_read(monkeypatch, tmp_path):
    _ready_gate(
        monkeypatch, tmp_path, actions={".github/workflows/release.yml": "CONFLICT"}, package_name=None
    )
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github")
    assert caught.value.code == "PUBLISH_NOT_READY"
    assert "package-name in .github/workflows/release.yml cannot be read" in caught.value.message
    assert "package-name: demo-1.0.0.neko-plugin" in caught.value.message
    # The workflow update refuses such a file, so it is not offered as the way out.
    assert "--upgrade-github-actions" not in caught.value.message


def test_the_gate_never_puts_an_unquotable_name_next_to_its_command(monkeypatch, tmp_path):
    from plugin.neko_plugin_cli.commands import release_cmd

    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)
    # No Windows quoting keeps %PATH% literal; pasted bare, & would run calc.
    _ready_gate(monkeypatch, tmp_path, branch="feat", upstream="origin/a%PATH%&calc&", head_pushed=False)
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github")
    assert caught.value.message.endswith(
        "HEAD is not pushed to its origin branch; push to an origin branch whose name a terminal can take literally"
    )
    assert "calc" not in caught.value.message


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (
            {"branch": "a%PATH%&calc&", "upstream": None, "head_pushed": None},
            "the current branch has no upstream; run git push -u origin HEAD",
        ),
        (
            {"branch": "$(calc)", "upstream": "fork/main", "head_pushed": False},
            "the current branch does not track a branch on origin; run git push -u origin HEAD",
        ),
        (
            {"upstream": "fork/$(calc)", "head_pushed": False},
            "the current branch does not track a branch on origin; run git push -u origin HEAD",
        ),
        (
            # Same name on origin: git push origin HEAD needs no name, so the
            # sentence must not carry it either.
            {"branch": "a%PATH%&calc&", "upstream": "origin/a%PATH%&calc&", "head_pushed": False},
            "HEAD is not pushed yet; run git push origin HEAD",
        ),
        (
            {"branch": "feat x", "upstream": None, "head_pushed": None},
            'branch "feat x" has no upstream; run git push -u origin HEAD',
        ),
    ],
)
def test_the_gate_leaves_an_unquotable_name_out_of_the_push_hint(monkeypatch, tmp_path, state, expected):
    from plugin.neko_plugin_cli.commands import release_cmd

    # Pasting the whole sentence must not run anything either: names beside
    # the command are quoted, and one no Windows quoting keeps literal is left out.
    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)
    _ready_gate(monkeypatch, tmp_path, **state)
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github")
    assert caught.value.message.endswith(expected)
    assert "calc" not in caught.value.message


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({}, None),
        ({"head_pushed": None, "upstream": None}, "git push -u origin HEAD"),
        ({"head_pushed": False, "upstream": "fork/main"}, "git push -u origin HEAD"),
        ({"head_pushed": False}, "git push origin HEAD"),
        ({"head_pushed": False, "upstream": "origin/feature/x"}, "git push origin HEAD:refs/heads/feature/x"),
        ({"head_pushed": None, "upstream": None, "detached": True, "branch": None}, None),
        ({"head": None, "head_pushed": None}, None),
    ],
)
def test_the_status_carries_the_push_command_the_gate_names(state, expected):
    from plugin.neko_plugin_cli.repo_state import RepoState
    from plugin.server.application.plugin_publish_status import repository_status

    assert repository_status(RepoState(**{**_READY, **state}))["push_command"] == expected


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize("branch", ["$(calc)", "a%PATH%&calc&", 'a"&calc&"'])
def test_the_status_never_holds_a_raw_name_a_shell_would_run(monkeypatch, windows, branch):
    from plugin.neko_plugin_cli.commands import release_cmd
    from plugin.neko_plugin_cli.repo_state import RepoState
    from plugin.server.application.plugin_publish_status import repository_status

    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", windows)
    same = repository_status(RepoState(**{**_READY, "branch": branch, "upstream": f"origin/{branch}", "head_pushed": False}))
    assert same["push_command"] == "git push origin HEAD"
    other = repository_status(RepoState(**{**_READY, "upstream": f"origin/{branch}", "head_pushed": False}))
    if windows:
        # Nothing keeps these literal in both cmd and PowerShell: no command
        # and no placeholder to fill in by hand.
        assert same["branch_argument"] is None
        assert same["upstream_argument"] is None
        assert other["push_command"] is None
    else:
        assert same["branch_argument"] == shlex.quote(branch)
        assert same["upstream_argument"] == shlex.quote(f"origin/{branch}")
        assert other["push_command"] == f"git push origin {shlex.quote(f'HEAD:refs/heads/{branch}')}"
    assert not {"push_fill_in", "branch_fill_in", "set_upstream_command"} & same.keys()
    assert repository_status(RepoState(**{**_READY, "branch": None, "detached": True}))["branch_argument"] is None
    plain = repository_status(RepoState(**_READY))
    assert plain["upstream_argument"] == "origin/main"
    assert repository_status(RepoState(**{**_READY, "upstream": None}))["upstream_argument"] is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.skipif(sys.platform == "win32", reason="runs the command in sh")
def test_the_status_push_command_works_when_a_tag_has_the_branch_name(tmp_path):
    from plugin.neko_plugin_cli.repo_state import read_repo_state
    from plugin.server.application.plugin_publish_status import repository_status

    def git(cwd, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=cwd, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git(tmp_path, "init", "-q", "--bare", "origin.git")
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    (repo / "plugin.toml").write_text("[plugin]\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "first")
    git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    # "git push -u origin main" fails here: src refspec main matches more than one.
    git(repo, "tag", "main")
    for upstream_setup in ([], ["push", "-q", "-u", "origin", "HEAD"]):
        if upstream_setup:
            git(repo, *upstream_setup)
            git(repo, "commit", "-q", "--allow-empty", "-m", "second")
        command = repository_status(read_repo_state(repo, version="0.1.0"))["push_command"]
        assert command in {"git push -u origin HEAD", "git push origin HEAD"}
        subprocess.run(["sh", "-c", command], cwd=repo, check=True, capture_output=True)
        assert git(tmp_path / "origin.git", "rev-parse", "refs/heads/main") == git(repo, "rev-parse", "HEAD")
    assert git(repo, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"


def test_the_gate_requires_the_current_release_workflow(monkeypatch, tmp_path):
    _ready_gate(monkeypatch, tmp_path, actions={".github/workflows/release.yml": "UPGRADE"})
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github_and_market")
    assert "release.yml is UPGRADE" in caught.value.message
    assert "apply the workflow update in the plugin workbench" in caught.value.message


@pytest.mark.parametrize("name", ["%USERPROFILE%", "$(calc)"])
def test_the_release_workflow_hint_never_shows_an_unquotable_directory(monkeypatch, tmp_path, name):
    from plugin.neko_plugin_cli.commands import release_cmd

    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)
    # No Windows quoting keeps %VAR% or $(...) literal: no command with the
    # path, and no raw path to paste into one.
    source_dir = tmp_path / name
    source_dir.mkdir()
    _ready_gate(monkeypatch, source_dir, actions={".github/workflows/release.yml": "UPGRADE"})
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github_and_market")
    assert "rename or move the folder" in caught.value.message
    assert name not in caught.value.message


def test_the_release_workflow_hint_quotes_the_source_directory(monkeypatch, tmp_path):
    from plugin.neko_plugin_cli.commands.release_cmd import _plugin_dir_argument

    source_dir = tmp_path / "my plugins"
    source_dir.mkdir()
    _ready_gate(monkeypatch, source_dir, actions={".github/workflows/release.yml": "UPGRADE"})
    with pytest.raises(ServerDomainError) as caught:
        tasks._local_gate("p", "github_and_market")
    target = _plugin_dir_argument(source_dir, "")
    assert target != str(source_dir)
    assert f"run neko-plugin setup-repo {target} --upgrade-github-actions" in caught.value.message


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ({"visibility": "private"}, "is private"),
        ({"visibility": "not_found"}, "not visible on GitHub"),
        ({"tag": "elsewhere"}, "remote tag v0.1.0 already points at another commit"),
    ],
)
async def test_github_publish_refuses_what_github_already_rules_out(
    app, tmp_path, monkeypatch, remote, expected
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path, remote=remote)
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
    assert response.status_code == 409
    assert expected in response.json()["detail"]["message"]


async def test_market_notify_skips_local_checks_and_reads_the_release_fresh(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    reads = _ready_gate(
        monkeypatch,
        tmp_path,
        worktree_clean=False,
        dirty_paths=("wip.py",),
        head_pushed=False,
        published_name="demo-0.1.0.neko-plugin",
        remote={"release": {"state": "published", "missing_assets": [], 'workflow': 'success', 'ready': True}},
    )
    monkeypatch.setattr(tasks.subprocess, "Popen", _scripted_process(["[OK] Market published"]))
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"}
        )
    assert response.status_code == 202, response.text
    await _wait_terminal(record.project_id)
    assert reads and all(fresh for _args, fresh in reads)
    # The Release is checked for the file name its own release.yml set.
    assert all(args[-1] == "demo-0.1.0.neko-plugin" for args, _fresh in reads)


async def test_market_notify_on_an_unreachable_github_says_so(app, tmp_path, monkeypatch):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path, remote={"reachable": False, "release": {"state": "unknown", "missing_assets": [], 'workflow': 'unknown', 'ready': False}})
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"}
        )
    assert response.status_code == 409
    assert "could not be reached" in response.json()["detail"]["message"]


@pytest.mark.parametrize("workflow", ["running", "failure", "unknown", "not_run"])
async def test_market_notify_waits_for_a_successful_release_workflow(app, tmp_path, monkeypatch, workflow):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path, remote={"release": {
        "state": "published", "missing_assets": [], "workflow": workflow, "ready": False,
    }})
    async with client(app) as http:
        response = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"}
        )
    assert response.status_code == 409
    assert "must complete successfully" in response.json()["detail"]["message"]


@pytest.mark.parametrize("visibility", ["private", "not_found"])
async def test_market_notify_rejects_non_public_repositories(app, tmp_path, monkeypatch, visibility):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path, remote={"visibility": visibility})
    async with client(app) as http:
        response = await http.post(f"/plugin-projects/{record.project_id}/publish", json={"mode": "market_notify"})
    assert response.status_code == 409
    assert "public GitHub repository" in response.json()["detail"]["message"]


async def test_github_publish_gives_the_cli_a_release_wait_inside_the_server_budget(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setenv("NEKO_PLUGIN_PUBLISH_BUDGET", "1000")
    fake = _scripted_process(["[OK] done"])
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)
    async with client(app) as http:
        await http.post(f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"})
    await _wait_terminal(record.project_id)
    argv = fake.calls[0]
    assert argv[argv.index("--timeout") + 1] == "700"
    assert "--market-wait" not in argv


async def test_publish_to_the_market_gives_the_cli_its_market_wait(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setenv("NEKO_PLUGIN_MARKET_WAIT", "600")
    fake = _scripted_process(["[MARKET] status=published", "[OK] done"])
    monkeypatch.setattr(tasks.subprocess, "Popen", fake)
    async with client(app) as http:
        await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github_and_market"}
        )
    await _wait_terminal(record.project_id)
    argv = fake.calls[0]
    assert argv[argv.index("--market-wait") + 1] == "600"


async def test_failure_message_carries_the_git_cause_line(app, tmp_path, monkeypatch, no_psutil):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tasks.subprocess,
        "Popen",
        _scripted_process(
            [
                "[FAIL] GitHub publication failed: To https://github.com/owner/repo.git",
                " ! [rejected]        v0.1.0 -> v0.1.0 (already exists)",
                "hint: Updates were rejected because the tag already exists in the remote.",
            ],
            returncode=1,
        ),
    )
    async with client(app) as http:
        await http.post(f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"})
    finished = await _wait_terminal(record.project_id)
    assert finished["message"] == (
        "[FAIL] GitHub publication failed: To https://github.com/owner/repo.git"
        " | ! [rejected]        v0.1.0 -> v0.1.0 (already exists)"
    )


async def test_timeout_after_the_tag_was_pushed_says_the_release_may_follow(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    reads = _ready_gate(monkeypatch, tmp_path, published_name="demo-0.1.0.neko-plugin")
    monkeypatch.setenv("NEKO_PLUGIN_PUBLISH_BUDGET", "1")
    monkeypatch.setattr(tasks.subprocess, "Popen", _blocking_process())
    async with client(app) as http:
        await http.post(f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"})

        async def tag_pushed(*args, fresh=False):
            reads.append((args, fresh))
            return {**_REMOTE, "tag": "at_head"}

        monkeypatch.setattr(tasks, "read_remote_github", tag_pushed)
    finished = await _wait_terminal(record.project_id)
    assert finished["status"] == "failed"
    assert "after tag v0.1.0 was pushed" in finished["message"]
    assert "Notify the Market once it appears" in finished["message"]
    assert reads[-1][1] is True
    assert {args[-1] for args, _fresh in reads} == {"demo-0.1.0.neko-plugin"}


async def test_publish_waits_for_a_precheck_of_the_same_project(
    app, tmp_path, monkeypatch, no_psutil
):
    record = store.add_record(tmp_path)
    _ready_gate(monkeypatch, tmp_path)
    monkeypatch.setattr(tasks.subprocess, "Popen", _scripted_process(["[OK] done"]))
    commands.claim_project(record.project_id, "precheck")
    async with client(app) as http:
        busy = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
        assert busy.status_code == 409
        assert busy.json()["detail"]["code"] == "PLUGIN_OPERATION_BUSY"
        assert "precheck" in busy.json()["detail"]["message"]
        commands.release_project(record.project_id)
        started = await http.post(
            f"/plugin-projects/{record.project_id}/publish", json={"mode": "github"}
        )
        assert started.status_code == 202
    await _wait_terminal(record.project_id)
    # The finished task hands the project back.
    for _ in range(50):
        if record.project_id not in commands._busy:
            break
        await asyncio.sleep(0.02)
    assert record.project_id not in commands._busy


@pytest.mark.parametrize("stop", ["cancel", "timeout"])
async def test_slow_spawn_does_not_block_polling_and_termination_reaps_the_child(tmp_path, monkeypatch, stop):
    task = tasks._Task("slow-spawn", "project", "github")
    entered, release = threading.Event(), threading.Event()
    child = _scripted_process([])(["ignored"])
    terminated = []

    def start(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return child

    monkeypatch.setattr(tasks, "start_cli", start)
    monkeypatch.setattr(tasks, "terminate_process_tree", terminated.append)
    with tasks._lock:
        tasks._tasks[task.task_id] = task
        tasks._latest[task.project_id] = task.task_id
    streaming = asyncio.create_task(
        asyncio.to_thread(
            tasks._stream, task, ["ignored"], ToolEnvironment(Path(sys.executable), tmp_path, {})
        )
    )
    assert await asyncio.to_thread(entered.wait, 2)
    try:
        snapshot = await asyncio.wait_for(asyncio.to_thread(tasks.latest_publish_task, task.project_id), 1)
        assert snapshot["status"] == "queued"
        if stop == "cancel":
            await tasks.cancel_publish(task.project_id, task.task_id)
        else:
            await asyncio.to_thread(tasks._terminate, task)
    finally:
        release.set()
        result = await streaming
    assert result == (None, "")
    assert terminated == [child]
    assert task.process is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["publish", "acquire"])
@pytest.mark.parametrize("claim_fails", [False, True])
async def test_request_cancellation_drains_inflight_project_claim(
    isolated_state, monkeypatch, operation, claim_fails,
):
    """Cancellation cannot orphan a claim still running in the thread pool."""
    project_id = "cancellation-during-claim"
    entered = threading.Event()
    finish_claim = threading.Event()
    worker_finished = asyncio.Event()
    original_claim = commands.claim_project

    def delayed_claim(*args):
        entered.set()
        assert finish_claim.wait(5)
        if claim_fails:
            raise RuntimeError("claim failed")
        original_claim(*args)

    async def worker(task, *args):
        commands.release_project(task.project_id)
        worker_finished.set()

    monkeypatch.setattr(commands, "claim_project", delayed_claim)
    monkeypatch.setattr(tasks, "claim_project", delayed_claim)
    monkeypatch.setattr(tasks, "_require_publish_registration", lambda *args: None)
    monkeypatch.setattr(tasks, "_run_task", worker)
    if operation == "publish":
        task = tasks._Task("cancel-claim-task", project_id, "github")
        gate = tasks._Gate(isolated_state, isolated_state, "demo", "owner/repo", None, "v1", "demo.neko-plugin")
        invocation = tasks._queue_publish(task, [], gate, 30)
    else:
        invocation = commands.acquire_project(project_id, "precheck")
    request = asyncio.create_task(invocation)
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        request.cancel()
        await asyncio.sleep(0)
        request.cancel()
        await asyncio.sleep(0)
        assert not request.done()
        finish_claim.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, 3)
        if operation == "publish" and not claim_fails:
            await asyncio.wait_for(worker_finished.wait(), 3)
        else:
            assert not worker_finished.is_set()
        assert commands.project_operation_name(project_id) is None
    finally:
        finish_claim.set()
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        if tasks._workers:
            await asyncio.gather(*tasks._workers.values())


@pytest.mark.parametrize("name", ["$(calc)", "a%PATH%&calc&"])
def test_the_status_quotes_the_plugin_directory_for_the_guide(monkeypatch, name):
    from plugin.neko_plugin_cli.commands import release_cmd
    from plugin.server.application.plugin_publish_status import plugin_dir_status

    # PowerShell runs $(...) and cmd splits at &: no Windows quoting keeps
    # these literal, so the guide gets no argument (and asks to move the
    # folder) rather than a placeholder with the raw path beside it.
    source_dir = Path("C:/work") / name
    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", True)
    assert plugin_dir_status(source_dir) == {"plugin_dir_argument": None}
    # A plain path stays usable; on Windows str() gives C:\work\demo, which
    # gets double quotes (the backslash is not in the bare-word set).
    demo = Path("C:/work/demo")
    plain = str(demo) if str(demo) == "C:/work/demo" else f'"{demo}"'
    assert plugin_dir_status(demo) == {"plugin_dir_argument": plain}

    # POSIX single quotes keep both literal.
    monkeypatch.setattr(release_cmd, "_WINDOWS_SHELL", False)
    assert plugin_dir_status(source_dir) == {"plugin_dir_argument": shlex.quote(str(source_dir))}
