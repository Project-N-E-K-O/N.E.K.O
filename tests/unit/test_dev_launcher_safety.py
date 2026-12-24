"""Regression tests for launcher update safety and process ownership."""

from __future__ import annotations

import dataclasses
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev_launcher import __main__ as cli
from scripts.dev_launcher import backend, frontend, gitops
from scripts.dev_launcher.config import FastGithubConfig, FrontendConfig, LaunchConfig, UpdateConfig
from scripts.dev_launcher.logbus import LogBus
from scripts.dev_launcher.pipeline import KIND_CANCELLED, KIND_FRONTEND, Pipeline, PipelineResult, RunReport
from scripts.dev_launcher.state import LaunchState
from tests.support.loop_waits import WaitBudget
from tests.unit.test_dev_launcher import _commit_all, _config, _dev_config, _git


@pytest.fixture
def work(tmp_path):
    repo = tmp_path / "work"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "commit", "--allow-empty", "-m", "baseline")
    return repo


def test_status_timeout_does_not_attempt_an_update(work, monkeypatch):
    real_git = gitops.run_git

    def run(repo, args, **kwargs):
        assert args[0] not in {"fetch", "merge"}
        if args[:2] == ["--no-optional-locks", "status"]:
            return gitops.GitResult(124, "", "timed out", timed_out=True)
        return real_git(repo, args, **kwargs)

    monkeypatch.setattr(gitops, "run_git", run)
    monkeypatch.setattr(gitops, "official_origin_problem", lambda repo: None)
    bus = LogBus()
    repo = gitops.update_checkout(_config(work), bus, dry_run=False)

    assert not repo.attempted
    assert repo.skipped == "status"
    assert "timed out" in bus.text()


def test_changed_paths_preserve_unicode_and_the_rename_source(work):
    path = "frontend/plugin-manager/界 面.ts"
    (work / path).parent.mkdir(parents=True)
    (work / path).write_text("content", encoding="utf-8")
    _commit_all(work, "frontend source")
    before = gitops.current_head(work)
    _git(work, "-c", "core.quotePath=true", "mv", path, "moved.ts")
    _commit_all(work, "move out of frontend")

    paths = gitops.changed_paths(work, before, gitops.current_head(work))

    assert set(paths) == {path, "moved.ts"}
    assert frontend.frontend_files_changed(paths)


def test_diff_timeout_preserves_the_update_base_and_retries_sync(work, tmp_path, monkeypatch):
    base = gitops.current_head(work)
    (work / "uv.lock").write_text("new lockfile", encoding="utf-8")
    _commit_all(work, "dependency change")
    config = _config(work, state_path=tmp_path / "state.json", update=UpdateConfig(enabled=False))
    LaunchState(pending_update_base=base).save(config.state_path)
    real_git = gitops.run_git
    synced = []

    def run(repo, args, **kwargs):
        if args[0] == "diff":
            return gitops.GitResult(124, "", "timed out", timed_out=True)
        return real_git(repo, args, **kwargs)

    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "sync_dependencies", lambda *a, **k: synced.append(True) or True)
    with monkeypatch.context() as patch:
        patch.setattr(gitops, "run_git", run)
        assert not Pipeline(config, LogBus()).run().ok

    assert LaunchState.load(config.state_path).pending_update_base == base
    assert synced == []
    assert Pipeline(config, LogBus()).run().ok
    assert synced == [True]
    assert not LaunchState.load(config.state_path).pending_update_base


@pytest.mark.parametrize("content", ["{bad JSON", "[]", '{"deps_pending": null}'])
def test_corrupt_state_does_not_update_or_overwrite_the_record(tmp_path, monkeypatch, content):
    record = tmp_path / "state.json"
    record.write_text(content, encoding="utf-8")
    calls = []
    monkeypatch.setattr(gitops, "update_checkout", lambda *a, **k: calls.append(True))

    result = Pipeline(_config(tmp_path, state_path=record), LogBus()).run()

    assert not result.ok
    assert str(record) in result.failure.detail
    assert calls == []
    assert record.read_text(encoding="utf-8") == content


def test_unreadable_state_reports_the_path(tmp_path, monkeypatch):
    record = tmp_path / "state.json"
    real_read = Path.read_text

    def read(path, *args, **kwargs):
        if path == record:
            raise PermissionError("permission denied")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    result = Pipeline(_config(tmp_path, state_path=record), LogBus()).run()

    assert not result.ok
    assert str(record) in result.failure.detail
    assert "permission denied" in result.failure.detail


@pytest.mark.parametrize("interrupt", [False, True])
def test_build_wait_failure_cleans_up_the_process_tree(tmp_path, monkeypatch, interrupt):
    script = tmp_path / ("build.bat" if sys.platform == "win32" else "build.sh")
    script.touch()
    config = _config(tmp_path, frontend=FrontendConfig(build_script=script.name))
    events = []

    class Process:
        pid = 4321

        def wait(self, timeout):
            events.append("wait")
            if len(events) == 1:
                if interrupt:
                    raise KeyboardInterrupt
                raise subprocess.TimeoutExpired("build", timeout)
            return -1

        def poll(self):
            return -1

    def popen(command, **kwargs):
        if sys.platform == "win32":
            assert kwargs["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            assert kwargs["start_new_session"]
        return Process()

    monkeypatch.setattr(frontend.subprocess, "Popen", popen)
    if sys.platform == "win32":
        monkeypatch.setattr(frontend, "terminate_process_tree", lambda proc: events.append(proc.pid))
    else:
        monkeypatch.setattr(frontend.os, "killpg", lambda pid, sig: events.append(pid))
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            frontend.build_frontend(config, LogBus(), dry_run=False)
    else:
        assert not frontend.build_frontend(config, LogBus(), dry_run=False)
    assert events == ["wait", 4321, "wait"]


def test_build_timeout_stops_real_child_process(tmp_path):
    psutil = pytest.importorskip("psutil")
    spawner = tmp_path / "spawn.py"
    pid_file = tmp_path / "child.pid"
    spawner.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "pathlib.Path('child.pid').write_text(f'{os.getpid()} {child.pid}', encoding='ascii')\n"
        "time.sleep(30)\n",
        encoding="ascii",
    )
    if sys.platform == "win32":
        script = tmp_path / "build.bat"
        script.write_text(f'@"{sys.executable}" "{spawner}"\n', encoding="utf-8")
    else:
        script = tmp_path / "build.sh"
        script.write_text(
            f"#!/bin/sh\n{shlex.quote(sys.executable)} {shlex.quote(str(spawner))}\n", encoding="utf-8"
        )
        script.chmod(0o755)
    config = _config(tmp_path, frontend=FrontendConfig(build_script=script.name, build_timeout_seconds=3))
    bus = LogBus()

    def alive(pid):
        try:
            return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    try:
        assert not frontend.build_frontend(config, bus, dry_run=False)
        assert "前端构建超时" in bus.text()
        pids = [int(pid) for pid in pid_file.read_text(encoding="ascii").split()]
        assert len(pids) == 2
        budget = WaitBudget(2)
        while any(map(alive, pids)) and not budget.spent():
            time.sleep(0.02)
        assert not any(map(alive, pids))
    finally:
        if pid_file.is_file():
            for pid in reversed(pid_file.read_text(encoding="ascii").split()):
                try:
                    if alive(int(pid)):
                        psutil.Process(int(pid)).kill()
                except psutil.NoSuchProcess:
                    pass


def test_losing_readiness_stops_the_owned_backend(work, monkeypatch):
    config = dataclasses.replace(_dev_config(work), update=UpdateConfig(enabled=False))
    stopped = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(frontend, "stop_dev_servers", lambda *a: stopped.append("frontend"))
    monkeypatch.setattr(backend.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend.Backend, "spawn", lambda self: self.ports.update(main=12345))
    monkeypatch.setattr(backend.Backend, "stop", lambda self: stopped.append("backend"))
    monkeypatch.setattr(backend.Backend, "healthy", lambda self: backend.HealthSnapshot(False, "", {}, ()))
    monkeypatch.setattr(backend, "wait_until_ready", lambda *a, **k: backend.ReadyResult(ready=True))

    result = Pipeline(config, LogBus()).run()

    assert not result.ok
    assert not result.report.ready
    assert stopped == ["backend", "frontend"]


def test_interrupt_during_post_exit_drain_cleans_owned_processes(tmp_path, monkeypatch):
    calls = []

    def interrupt():
        raise KeyboardInterrupt

    child = SimpleNamespace(process=SimpleNamespace(wait=lambda: 0), drain_events=interrupt)
    pipeline = SimpleNamespace(
        run=lambda **kwargs: PipelineResult(ok=True, report=RunReport(), backend=child),
        stop_all=lambda: calls.append("stop"),
    )
    monkeypatch.setattr(cli, "Pipeline", lambda *args: pipeline)

    assert cli.run_once(_config(tmp_path), LogBus(), dry_run=False) == 130
    assert calls == ["stop"]


def test_route_status_redacts_credentials_without_changing_git_inputs(work, monkeypatch):
    mirror = "https://mirror-user:mirror-secret@example.invalid/repo.git?query-secret"
    proxy = "proxy-secret@localhost:8484"
    config = _config(
        work,
        update=UpdateConfig(mirrors=(mirror,)),
        fastgithub=FastGithubConfig(enabled=True, proxy=proxy),
    )
    monkeypatch.setattr(gitops, "official_origin_problem", lambda repo: None)
    monkeypatch.setattr(gitops, "probe_tcp", lambda *a, **k: True)
    progress = []
    bus = LogBus()

    real_git = gitops.run_git

    def fetch(repo, args, **kwargs):
        if args[0] != "fetch":
            return real_git(repo, args, **kwargs)
        endpoint = proxy if kwargs.get("extra_config") else args[1]
        return gitops.GitResult(1, "", f"could not connect to {endpoint}")

    monkeypatch.setattr(gitops, "run_git", fetch)
    gitops.update_checkout(config, bus, dry_run=False, on_progress=progress.append)

    assert "could not connect" in bus.text()
    for secret in ("mirror-user", "mirror-secret", "query-secret", "proxy-secret"):
        assert secret not in bus.text()
        assert all(secret not in line for line in progress)
    routes = gitops.build_pull_routes("main", mirrors=(mirror,), proxy=proxy)
    assert dict(routes[0].extra_config)["https.proxy"] == proxy
    assert routes[1].fetch_source == mirror


def test_status_does_not_refresh_index_when_a_file_mtime_changes(work):
    tracked = work / "track.txt"
    tracked.write_text("unchanged", encoding="utf-8")
    _commit_all(work, "track file")
    index = work / ".git" / "index"
    original = index.read_bytes()
    stat = tracked.stat()
    os.utime(tracked, (stat.st_atime, stat.st_mtime - 60))

    assert not gitops.workspace_is_dirty(work)
    assert index.read_bytes() == original

    assert _git(work, "status", "--porcelain") == ""
    assert index.read_bytes() != original  # The ordinary status would refresh it.


@pytest.mark.parametrize("mirror", [False, True])
def test_official_fast_forward_uses_full_ref_and_falls_back_after_mirror_diverges(work, monkeypatch, mirror):
    mirror_url = "https://example.invalid/mirror.git"
    common = gitops.current_head(work)
    _git(work, "commit", "--allow-empty", "-m", "local")
    before = gitops.current_head(work)
    _git(work, "branch", "origin/main", before)
    official = _git(work, "commit-tree", "HEAD^{tree}", "-p", before, "-m", "official")
    divergent = _git(work, "commit-tree", "HEAD^{tree}", "-p", common, "-m", "mirror")
    fetches = []
    mirror_merges = []
    real_git = gitops.run_git
    real_run = subprocess.run
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    monkeypatch.setenv("LANGUAGE", "zh_CN")

    def run_subprocess(command, **kwargs):
        if command[:3] == ["git", "merge", "--ff-only"]:
            assert kwargs["env"]["LC_ALL"] == "C"
            assert kwargs["env"]["LANGUAGE"] == "C"
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run_subprocess)

    def run(repo, args, **kwargs):
        if args[0] == "fetch":
            _, source, refspec = args
            fetches.append(source)
            commit = divergent if source == mirror_url else official
            return real_git(repo, ["update-ref", refspec.split(":", 1)[1], commit], timeout=10)
        result = real_git(repo, args, **kwargs)
        if args[0] == "merge" and args[-1].startswith("refs/dev-launcher/mirror-"):
            mirror_merges.append(not result.ok and gitops._diverged(result))
        return result

    monkeypatch.setattr(gitops, "run_git", run)
    monkeypatch.setattr(gitops, "official_origin_problem", lambda repo: None)
    update = UpdateConfig(mirrors=(mirror_url,) if mirror else ())
    result = gitops.update_checkout(_config(work, update=update), LogBus(), dry_run=False)

    assert fetches == ([mirror_url, "origin"] if mirror else ["origin"])
    assert mirror_merges == ([True] if mirror else [])
    assert result.updated and not result.diverged
    assert gitops.current_head(work) == official
    assert _git(work, "rev-parse", "refs/heads/origin/main") == before


def test_explicit_recovery_replaces_missing_base_with_durable_work(work, tmp_path, monkeypatch):
    record = tmp_path / "recovery.json"
    missing = "f" * len(gitops.current_head(work))
    LaunchState(pending_update_base=missing).save(record)
    config = _config(work, state_path=record, update=UpdateConfig(enabled=False))
    package = work / "frontend" / "plugin-manager" / "package.json"
    package.parent.mkdir(parents=True)
    package.write_text("{}", encoding="utf-8")

    bus = LogBus()
    assert not Pipeline(config, bus).run().ok
    assert "--recover-update" in bus.text()
    assert LaunchState.load(record).pending_update_base == missing

    args = cli.build_parser().parse_args(["--recover-update", "--no-update"])
    recovery = cli.apply_overrides(config, args)
    monkeypatch.setattr(gitops, "update_checkout", lambda *a, **k: pytest.fail("recovery must skip Git update"))
    save = LaunchState.save
    saved = []

    def save_state(state, path):
        save(state, path)
        saved.append(LaunchState.load(path))

    def sync(*_args, dry_run):
        if not dry_run:
            current = LaunchState.load(record)
            assert current.deps_pending and current.frontend_pending
            assert current.node_deps_pending == {"frontend/plugin-manager": True}
            assert not current.pending_update_base
        return True

    monkeypatch.setattr(LaunchState, "save", save_state)
    monkeypatch.setattr(frontend, "sync_dependencies", sync)
    monkeypatch.setattr(frontend, "ensure_node_dependencies", lambda *a, **k: False)
    assert Pipeline(recovery, LogBus()).run(dry_run=True).ok
    assert saved == []
    assert LaunchState.load(record).pending_update_base == missing

    result = Pipeline(recovery, LogBus()).run()
    assert not result.ok
    assert result.kind == KIND_FRONTEND
    assert result.report.frontend_degraded is True
    assert saved[0].pending_update_base == missing
    assert saved[0].deps_pending and saved[0].frontend_pending
    assert saved[0].node_deps_pending == {"frontend/plugin-manager": True}
    pending = LaunchState.load(record)
    assert not pending.pending_update_base
    assert not pending.deps_pending  # Successful sync is recorded independently.
    assert pending.frontend_pending  # Failed preparation still needs a retry.


@pytest.mark.parametrize("synced", [True, False])
def test_cancel_during_uv_sync_does_not_start_frontend(work, tmp_path, monkeypatch, synced):
    state_path = tmp_path / "launcher-state.json"
    project = "frontend/plugin-manager"
    package = work / project / "package.json"
    package.parent.mkdir(parents=True)
    package.write_text("{}", encoding="utf-8")
    launch = Pipeline(_config(work, state_path=state_path, update=UpdateConfig(enabled=False)), LogBus())
    LaunchState(deps_pending=True, frontend_pending=True, node_deps_pending={project: True}).save(state_path)

    def sync(*args, **kwargs):
        launch.cancel()
        return synced

    monkeypatch.setattr(frontend, "sync_dependencies", sync)
    monkeypatch.setattr(frontend, "ensure_node_dependencies", lambda *a, **k: pytest.fail("started npm after cancel"))
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: pytest.fail("built frontend after cancel"))
    result = launch.run()

    assert not result.ok and result.kind == KIND_CANCELLED
    assert result.report.deps_synced is synced
    saved = LaunchState.load(state_path)
    assert saved.deps_pending is not synced
    assert saved.frontend_pending
    assert saved.node_deps_pending == {project: True}


@pytest.mark.parametrize("reuse", [False, True])
def test_cancel_while_confirming_backend_readiness(work, monkeypatch, reuse):
    config = _config(work, update=UpdateConfig(enabled=False), launch=LaunchConfig())
    launch = Pipeline(config, LogBus())
    stopped = []
    spawned = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)

    def attach(instance):
        if reuse:
            instance.attached = True
            launch.cancel()
            return backend.HealthSnapshot(True, "existing", {}, ())
        return None

    def ready(*args, **kwargs):
        launch.cancel()
        return backend.ReadyResult(ready=True, instance_id="owned")

    monkeypatch.setattr(backend.Backend, "try_attach", attach)
    monkeypatch.setattr(backend.Backend, "spawn", lambda self: spawned.append(self))
    monkeypatch.setattr(backend.Backend, "stop", lambda self: stopped.append(self))
    monkeypatch.setattr(backend, "wait_until_ready", ready)
    result = launch.run()

    assert not result.ok and result.kind == KIND_CANCELLED
    assert not result.report.ready
    assert spawned == stopped
    assert len(stopped) == (0 if reuse else 1)


def test_cancel_after_dev_install_does_not_spawn_or_install_next_project(tmp_path, monkeypatch):
    config = _config(tmp_path, frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager", "second")))
    for name in config.frontend.dev_servers:
        package = tmp_path / "frontend" / name / "package.json"
        package.parent.mkdir(parents=True)
        package.write_text("{}", encoding="utf-8")
    installed = []
    stopped = False
    flags = {"frontend/plugin-manager": True, "frontend/second": True}

    def install(directory, *args, **kwargs):
        nonlocal stopped
        installed.append(directory.name)
        stopped = True
        return True

    monkeypatch.setattr(frontend.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend, "_port_open", lambda port: False)
    monkeypatch.setattr(frontend, "ensure_node_dependencies", install)
    monkeypatch.setattr(frontend.subprocess, "Popen", lambda *a, **k: pytest.fail("started Vite after cancel"))
    assert frontend.start_dev_servers(config, LogBus(), dry_run=False, pending=flags, should_stop=lambda: stopped) == []
    assert installed == ["plugin-manager"]
    assert flags == {"frontend/second": True}


def test_dev_health_recheck_keeps_a_clean_migration_handoff(work, monkeypatch):
    config = dataclasses.replace(_dev_config(work), update=UpdateConfig(enabled=False))
    saw = []
    stopped = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(backend.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend.Backend, "spawn", lambda self: self.ports.update(MAIN_SERVER_PORT=48911))
    monkeypatch.setattr(backend.Backend, "exited", lambda self: "health" in saw)

    def unhealthy(self):
        saw.append("health")
        return backend.HealthSnapshot(False, "", {}, ())

    monkeypatch.setattr(backend.Backend, "healthy", unhealthy)
    monkeypatch.setattr(backend.Backend, "exit_code", property(lambda self: 0))
    monkeypatch.setattr(backend.Backend, "drain_events", lambda self: saw.append("drained") or True)
    monkeypatch.setattr(backend.Backend, "relaunch_requested", lambda self: "drained" in saw)
    monkeypatch.setattr(backend.Backend, "stop", lambda self: stopped.append(self))
    monkeypatch.setattr(backend, "wait_until_ready", lambda *a, **k: backend.ReadyResult(ready=True))
    result = Pipeline(config, LogBus()).run()

    assert result.ok and not result.report.ready
    assert saw == ["health", "drained"]
    assert not stopped
    assert result.backend.relaunch_requested()


@pytest.mark.parametrize("mode", ["build", "dev"])
@pytest.mark.parametrize(
    ("asset_path", "should_rebuild"),
    [
        pytest.param("static/plugin-ui-sdk/display.js", True, id="sdk"),
        pytest.param("static/assets/tutorial/highlight/cat-paw.png", True, id="guide-highlight"),
        pytest.param("static/assets/tutorial/ghost-cursor/default-ghost-cursor.png", True, id="guide-cursor"),
        pytest.param("static/assets/tutorial/guide-audio/step-1.mp3", False, id="runtime-audio"),
    ],
)
def test_static_asset_changes_only_rebuild_packaged_inputs(work, tmp_path, monkeypatch, mode, asset_path, should_rebuild):
    state_path = tmp_path / "launcher-state.json"
    project = work / "frontend/plugin-manager"
    project.mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    asset = work / asset_path
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"old")
    _commit_all(work, "add project and static asset")
    base = gitops.current_head(work)
    asset.write_bytes(b"new")
    _commit_all(work, "update only the static asset")
    LaunchState(pending_update_base=base).save(state_path)
    config = _config(work, state_path=state_path, frontend=FrontendConfig(mode=mode), update=UpdateConfig(enabled=False))
    builds = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: builds.append(True) or True)
    result = Pipeline(config, LogBus()).run()

    assert result.ok
    assert builds == ([True] if should_rebuild else [])
    assert not frontend.frontend_files_changed(["static/plugin-ui-sdk/README.md", "static/app/app.js"])


@pytest.mark.parametrize(
    ("mode", "dev_servers", "should_build"),
    [
        ("dev", ("plugin-manager",), False),
        ("dev", ("plugin-manager", "react-neko-chat"), False),
        ("dev", ("react-neko-chat",), True),
        ("build", ("plugin-manager",), True),
    ],
)
def test_deferred_bundle_rebuilds_when_its_dev_server_is_removed(work, tmp_path, monkeypatch, mode, dev_servers, should_build):
    for project in ("plugin-manager", "react-neko-chat"):
        directory = work / "frontend" / project
        directory.mkdir(parents=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")
    _commit_all(work, "add frontend projects")
    base = gitops.current_head(work)
    (work / "frontend/plugin-manager/app.ts").write_text("export const version = 2", encoding="utf-8")
    _commit_all(work, "update only plugin-manager")

    record = tmp_path / "launch-state.json"
    LaunchState(pending_update_base=base).save(record)
    config = _config(
        work,
        state_path=record,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        update=UpdateConfig(enabled=False),
    )
    builds = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: builds.append(True) or True)

    assert Pipeline(config, LogBus()).run().ok
    assert builds == []
    saved = LaunchState.load(record)
    assert saved.static_build_stale
    assert not saved.pending_update_base

    next_config = dataclasses.replace(config, frontend=FrontendConfig(mode=mode, dev_servers=dev_servers))
    assert Pipeline(next_config, LogBus()).run().ok
    assert builds == ([True] if should_build else [])
    assert LaunchState.load(record).static_build_stale is (not should_build)


def test_legacy_stale_build_state_forces_one_dev_build(work, tmp_path, monkeypatch):
    record = tmp_path / "launch-state.json"
    record.write_text('{"static_build_stale": true}', encoding="utf-8")
    config = _config(
        work, state_path=record, frontend=FrontendConfig(mode="dev"), update=UpdateConfig(enabled=False)
    )
    builds = []
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: builds.append(True) or True)

    for _ in range(2):
        assert Pipeline(config, LogBus()).run().ok
    assert builds == [True]
    assert not LaunchState.load(record).static_build_stale


def test_deferred_build_projects_accumulate_and_survive_failed_build(work, tmp_path, monkeypatch):
    record = tmp_path / "launch-state.json"
    config = _config(
        work,
        state_path=record,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager", "react-neko-chat")),
        update=UpdateConfig(enabled=False),
    )
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: pytest.fail("still served by Vite"))

    for name in config.frontend.dev_servers:
        directory = work / "frontend" / name
        directory.mkdir(parents=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")
    _commit_all(work, "add frontend projects")
    for name in config.frontend.dev_servers:
        state = LaunchState.load(record)
        state.pending_update_base = gitops.current_head(work)
        state.save(record)
        (work / "frontend" / name / "app.ts").write_text("export const changed = true", encoding="utf-8")
        _commit_all(work, f"update {name}")
        assert Pipeline(config, LogBus()).run().ok

    stale = ("frontend/plugin-manager", "frontend/react-neko-chat")
    assert LaunchState.load(record).deferred_build_projects == stale
    only_chat = dataclasses.replace(config, frontend=FrontendConfig(mode="dev", dev_servers=("react-neko-chat",)))
    builds = []
    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: builds.append(True) or False)
    assert Pipeline(only_chat, LogBus()).run().ok
    assert builds == [True]
    assert LaunchState.load(record).frontend_pending
    assert LaunchState.load(record).deferred_build_projects == stale

    monkeypatch.setattr(frontend, "build_frontend", lambda *a, **k: builds.append(True) or True)
    assert Pipeline(only_chat, LogBus()).run().ok
    assert builds == [True, True]
    saved = LaunchState.load(record)
    assert not saved.frontend_pending
    assert saved.deferred_build_projects == ()
