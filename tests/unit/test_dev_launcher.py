"""Developer-mode launcher backend: configuration, git update, and readiness.

The launcher is a package under ``scripts/``; these tests exercise it without a
display, without network access, and without touching the real checkout.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from io import StringIO
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace

import pytest

from scripts.dev_launcher import backend as backend_mod
from scripts.dev_launcher import frontend as frontend_mod
from scripts.dev_launcher import gitops
from scripts.dev_launcher.config import (
    ConfigError,
    FastGithubConfig,
    FrontendConfig,
    LauncherConfig,
    LaunchConfig,
    RepoConfig,
    StartupConfig,
    UpdateConfig,
    example_toml,
    load_config,
)
from scripts.dev_launcher.errors import build_failure, classify, diagnostics_report
from scripts.dev_launcher.logbus import LogBus
from scripts.dev_launcher.pipeline import KIND_REPO, Pipeline
from scripts.dev_launcher.state import LaunchState
from tests.process_isolation import child_process_env


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


def test_example_config_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "dev_launcher.toml"
    path.write_text(example_toml(), encoding="utf-8")

    config = load_config(path)

    assert config.repo.branch == "main"
    assert config.update.mirrors == ()
    assert config.frontend.mode == "build"
    assert config.fastgithub.enabled is False
    assert config.launch.command == ("uv", "run", "python", "launcher.py")
    assert "[ui]" not in example_toml()
    assert "on_dirty" not in example_toml()


def test_missing_repo_path_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("[update]\nenabled = true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="repo.path"):
        load_config(path)


def test_stash_mode_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text('[repo]\npath = "x"\n[update]\non_dirty = "stash"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="on_dirty"):
        load_config(path)


def test_unknown_frontend_mode_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text('[repo]\npath = "x"\n[frontend]\nmode = "watch"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="frontend.mode"):
        load_config(path)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_non_finite_timeouts_are_rejected(tmp_path: Path, value: str) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(f'[repo]\npath = "x"\n[startup]\ntimeout_seconds = {value}\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="finite"):
        load_config(path)


def test_relative_repo_path_resolves_against_config(tmp_path: Path) -> None:
    path = tmp_path / "dev_launcher.toml"
    path.write_text('[repo]\npath = "repo"\n', encoding="utf-8")

    assert load_config(path).repo.path == (tmp_path / "repo").resolve()


# --------------------------------------------------------------------------- #
# Git plumbing
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _seed(root: Path) -> tuple[Path, Path]:
    """A bare origin plus a work clone already tracking main."""
    bare = root / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "v1")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-u", "origin", "main")
    work = root / "work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    return seed, work


def _config(work: Path, **overrides) -> LauncherConfig:
    base = dict(
        repo=RepoConfig(path=work, branch="main"),
        update=UpdateConfig(),
        frontend=FrontendConfig(),
        fastgithub=FastGithubConfig(),
        launch=LaunchConfig(enabled=False),
    )
    base.update(overrides)
    return LauncherConfig(**base)


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


@pytest.fixture
def official_origin(monkeypatch):
    """Temp repositories cannot carry a GitHub origin; the guard is tested separately."""
    monkeypatch.setattr(gitops, "official_origin_problem", lambda repo: None)


@pytest.mark.usefixtures("official_origin")
def test_update_pulls_new_commits(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.updated is True
    assert gitops.current_head(work) == gitops.current_head(seed)


@pytest.mark.usefixtures("official_origin")
def test_update_uses_fetch_then_merge_and_tracks_origin(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")

    gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    # The tracking ref maintain_local reads must move with the work tree.
    assert _git(work, "rev-parse", "origin/main") == _git(seed, "rev-parse", "main")


def test_non_official_origin_is_not_pulled(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    before = gitops.current_head(work)
    bus = LogBus()

    outcome = gitops.update_checkout(_config(work), bus, dry_run=False)

    assert outcome.attempted is False
    assert outcome.skipped == "origin"
    assert gitops.current_head(work) == before
    assert any("官方仓库" in line for line in bus.tail(20))


@pytest.mark.usefixtures("official_origin")
def test_dirty_worktree_is_never_stashed(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    before = gitops.current_head(work)
    (work / "README.md").write_text("local\n", encoding="utf-8")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.attempted is False
    assert outcome.skipped == "dirty"
    assert gitops.current_head(work) == before
    assert (work / "README.md").read_text(encoding="utf-8") == "local\n"
    assert _git(work, "stash", "list") == ""


@pytest.mark.usefixtures("official_origin")
def test_feature_branch_is_not_updated(tmp_path: Path) -> None:
    _seed_, work = _seed(tmp_path)
    _git(work, "switch", "-c", "feature/x")
    before = gitops.current_head(work)

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.skipped == "branch"
    assert gitops.current_head(work) == before


@pytest.mark.usefixtures("official_origin")
def test_local_branch_points_at_maintain_local(tmp_path: Path) -> None:
    _seed_, work = _seed(tmp_path)
    _git(work, "switch", "-c", "local/neko")
    bus = LogBus()

    outcome = gitops.update_checkout(_config(work), bus, dry_run=False)

    assert outcome.skipped == "branch"
    assert any("maintain_local" in line for line in bus.tail(20))


@pytest.mark.usefixtures("official_origin")
def test_detached_head_is_not_updated(tmp_path: Path) -> None:
    _seed_, work = _seed(tmp_path)
    _git(work, "checkout", "--detach", "HEAD")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.skipped == "detached"


@pytest.mark.usefixtures("official_origin")
def test_diverged_branch_is_reported_and_not_merged(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (work / "local.txt").write_text("mine\n", encoding="utf-8")
    _commit_all(work, "local")
    local_head = gitops.current_head(work)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.diverged is True
    assert gitops.current_head(work) == local_head


def test_pull_routes_prefer_proxy_then_mirrors_then_direct() -> None:
    routes = gitops.build_pull_routes(
        "main", mirrors=["https://mirror.example/N.E.K.O.git"], proxy="http://127.0.0.1:38457"
    )

    assert [route.label for route in routes] == [
        "FastGithub 代理 http://127.0.0.1:38457",
        "镜像 https://mirror.example/N.E.K.O.git",
        "直连 origin",
    ]
    assert routes[0].extra_config[0] == ("http.proxy", "http://127.0.0.1:38457")
    assert routes[0].merge_ref == routes[-1].merge_ref == "refs/remotes/origin/main"
    assert routes[1].merge_ref.startswith("refs/dev-launcher/mirror-")
    assert routes[-1].extra_config == ()


@pytest.mark.parametrize(
    ("proxy", "expected"),
    [
        ("http://127.0.0.1:38457", ("127.0.0.1", 38457)),
        ("127.0.0.1:9050", ("127.0.0.1", 9050)),
        ("https://proxy.example", ("proxy.example", 443)),
        ("not a url", None),
        ("http://127.0.0.1:bad", None),
        ("http://127.0.0.1:99999", None),
    ],
)
def test_proxy_endpoint_parsing(proxy: str, expected) -> None:
    assert gitops.proxy_endpoint(proxy) == expected


def test_fastgithub_probe_only_sees_a_listening_port() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert gitops.probe_tcp("127.0.0.1", port, timeout=1.0) is True

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
    assert gitops.probe_tcp("127.0.0.1", dead_port, timeout=0.5) is False


def test_build_outputs_come_from_maintain_local() -> None:
    from scripts.maintain_local import BUILD_OUTPUTS

    assert frontend_mod.BUILD_OUTPUTS is BUILD_OUTPUTS


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #


def test_pipeline_reports_a_non_repository_and_uses_the_usage_exit_kind(tmp_path: Path) -> None:
    result = Pipeline(_config(tmp_path), LogBus()).run(dry_run=True)

    assert result.ok is False
    assert result.kind == KIND_REPO


def test_pipeline_dry_run_changes_nothing(tmp_path: Path, official_origin) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    before = gitops.current_head(work)

    result = Pipeline(_config(work), LogBus(), state=LaunchState()).run(dry_run=True)

    assert result.ok is True
    assert result.report.updated is False
    assert gitops.current_head(work) == before


def test_pipeline_hands_a_callable_stop_hook_to_the_wait_loop(tmp_path: Path, monkeypatch, official_origin) -> None:
    """Regression: passing ``self.cancelled`` (a bool) broke the first real launch."""
    _seed_, work = _seed(tmp_path)
    seen: dict[str, object] = {}

    def fake_wait(backend, config, *, on_progress=None, should_stop=None):
        seen["callable"] = callable(should_stop)
        assert should_stop() is False
        return backend_mod.ReadyResult(ready=True, instance_id="inst-x", ports={"MAIN_SERVER_PORT": 1})

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(backend_mod, "wait_until_ready", fake_wait)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert seen["callable"] is True
    assert result.ok is True
    assert result.report.ready is True


def test_pipeline_reuses_the_attach_snapshot(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    calls: list[str] = []

    def attach(self):
        calls.append("attach")
        return backend_mod.HealthSnapshot(True, "inst-attached", {"MAIN_SERVER_PORT": "main"}, ())

    def healthy(self):
        calls.append("healthy")
        return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", attach)
    monkeypatch.setattr(backend_mod.Backend, "healthy", healthy)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert result.report.ready is True
    assert result.report.instance_id == "inst-attached"
    assert calls == ["attach"]


def test_pipeline_stops_a_spawned_backend_when_startup_fails(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    stopped: list[bool] = []

    class FakeBackend:
        attached = False
        process = None
        ports: dict = {}

        def __init__(self, config, bus):
            pass

        def try_attach(self):
            return None

        def spawn(self):
            pass

        def stop(self, **kwargs):
            stopped.append(True)

    def fake_wait(backend, config, *, on_progress=None, should_stop=None):
        return backend_mod.ReadyResult(ready=False, reason="超时", exit_code=None)

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod, "Backend", FakeBackend)
    monkeypatch.setattr(backend_mod, "wait_until_ready", fake_wait)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is False
    assert stopped == [True]


def test_pipeline_cleans_up_when_the_wait_loop_raises(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    stopped: list[bool] = []

    class FakeBackend:
        attached = False
        process = None
        ports: dict = {}

        def __init__(self, config, bus):
            pass

        def try_attach(self):
            return None

        def spawn(self):
            pass

        def stop(self, **kwargs):
            stopped.append(True)

    def exploding_wait(backend, config, *, on_progress=None, should_stop=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod, "Backend", FakeBackend)
    monkeypatch.setattr(backend_mod, "wait_until_ready", exploding_wait)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    with pytest.raises(RuntimeError, match="boom"):
        Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert stopped == [True]


def test_pipeline_retries_a_pending_dependency_sync(tmp_path: Path, monkeypatch, official_origin) -> None:
    seed, work = _seed(tmp_path)
    calls: list[bool] = []

    def fake_sync(config, bus, *, dry_run):
        calls.append(True)
        return True

    monkeypatch.setattr(frontend_mod, "sync_dependencies", fake_sync)
    config = _config(work)
    state = LaunchState(deps_pending=True)

    Pipeline(config, LogBus(), state=state).run(dry_run=False)

    assert calls == [True]
    assert state.deps_pending is False


def test_pipeline_retries_a_pending_frontend_build(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    calls: list[bool] = []

    def fake_build(config, bus, *, dry_run):
        calls.append(True)
        return True

    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    state = LaunchState(frontend_pending=True)

    Pipeline(_config(work), LogBus(), state=state).run(dry_run=False)

    assert calls == [True]
    assert state.frontend_pending is False


# --------------------------------------------------------------------------- #
# Readiness
# --------------------------------------------------------------------------- #


def test_parse_event_line_reads_the_envelope() -> None:
    event = backend_mod.parse_event_line(
        'NEKO_EVENT {"source":"neko_launcher","event":"startup_ready","payload":{"instance_id":"abc"}}'
    )

    assert event is not None
    assert event.name == "startup_ready"
    assert event.payload["instance_id"] == "abc"


def test_parse_event_line_ignores_plain_output() -> None:
    assert backend_mod.parse_event_line("正在启动服务器...") is None
    assert backend_mod.parse_event_line("NEKO_EVENT not-json") is None


def test_parse_event_matches_launcher_core_format(capsys) -> None:
    """The real emitter is the contract; a format change must break this test."""
    from launcher_core.runtime import emit_frontend_event

    emit_frontend_event("startup_ready", {"instance_id": "abc", "selected": {"MAIN_SERVER_PORT": 48911}})
    line = [line for line in capsys.readouterr().out.splitlines() if line.startswith("NEKO_EVENT ")][-1]

    event = backend_mod.parse_event_line(line)

    assert event is not None
    assert event.name == "startup_ready"
    assert event.payload["instance_id"] == "abc"
    assert event.payload["selected"]["MAIN_SERVER_PORT"] == 48911


def _serve(handler) -> tuple:
    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _health_handler(app: str, instance_id: str, service: str = "main"):
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps(
                {"app": app, "service": service, "status": "ok", "instance_id": instance_id}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def test_health_requires_the_app_signature() -> None:
    server, port = _serve(_health_handler("N.E.K.O", "inst-1"))
    try:
        assert backend_mod.http_health(port, timeout=2) is not None
    finally:
        server.shutdown()
        server.server_close()

    server, port = _serve(_health_handler("something-else", "inst-1"))
    try:
        assert backend_mod.http_health(port, timeout=2) is None
    finally:
        server.shutdown()
        server.server_close()


def _run_launcher_probe(tmp_path: Path, source: str, *args: str, env=None) -> str:
    result = subprocess.run(
        [sys.executable, "-c", dedent(source), *args],
        cwd=PROJECT_ROOT,
        env={**child_process_env(tmp_path / "runtime", env), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return result.stdout


def test_health_probe_ignores_env_proxy(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler

    requests: list[str] = []

    class RejectingProxy(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            requests.append(self.path)
            self.send_error(502)

    server, port = _serve(_health_handler("N.E.K.O", "inst-1"))
    proxy, proxy_port = _serve(RejectingProxy)
    try:
        # Import the launcher in a fresh process so an opener accidentally built
        # with the default proxy handlers at import time is also caught.
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        env = dict(os.environ)
        env.pop("REQUEST_METHOD", None)  # Avoid urllib's CGI-specific proxy behavior.
        env.update(
            http_proxy=proxy_url, HTTP_PROXY=proxy_url,
            no_proxy="example.invalid", NO_PROXY="example.invalid",
        )
        _run_launcher_probe(
            tmp_path,
            """
            import sys
            import urllib.error
            import urllib.request
            from scripts.dev_launcher import backend

            port = int(sys.argv[1])
            url = f"http://127.0.0.1:{port}/health"
            try:
                with urllib.request.build_opener().open(url, timeout=2):
                    raise AssertionError("the default opener must use the rejecting proxy")
            except urllib.error.HTTPError as exc:
                if exc.code != 502:
                    raise
            health = backend.http_health(port, timeout=2)
            if health is None or health.get("instance_id") != "inst-1":
                raise AssertionError("the launcher probe must reach the actual health endpoint")
            """,
            str(port),
            env=env,
        )
        assert requests == [f"http://127.0.0.1:{port}/health"]
    finally:
        for listener in (server, proxy):
            listener.shutdown()
            listener.server_close()


def test_all_services_must_share_one_instance() -> None:
    main_server, main_port = _serve(_health_handler("N.E.K.O", "inst-1"))
    memory_server, memory_port = _serve(_health_handler("N.E.K.O", "inst-1", "memory"))
    tool_server, tool_port = _serve(_health_handler("N.E.K.O", "inst-2", "agent"))
    ports = {
        "MAIN_SERVER_PORT": main_port,
        "MEMORY_SERVER_PORT": memory_port,
        "TOOL_SERVER_PORT": tool_port,
    }
    try:
        snapshot = backend_mod.probe_services(ports, timeout=2)
    finally:
        for server in (main_server, memory_server, tool_server):
            server.shutdown()
            server.server_close()

    assert snapshot.ready is False
    assert snapshot.instance_id == ""


def test_wait_fails_fast_when_the_process_exits(tmp_path: Path) -> None:
    class Dead:
        ports: dict = {}

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return True

        @property
        def exit_code(self) -> int:
            return 7

    started = time.monotonic()
    result = backend_mod.wait_until_ready(
        Dead(), _config(tmp_path, startup=StartupConfig(timeout_seconds=20, slow_seconds=20))
    )

    assert result.ready is False
    assert result.exit_code == 7
    assert time.monotonic() - started < 5


def test_wait_waits_for_the_expected_instance(tmp_path: Path) -> None:
    class Foreign:
        """Ports answer, but they belong to another launcher's instance."""

        ports = {"MAIN_SERVER_PORT": 1, "MEMORY_SERVER_PORT": 2, "TOOL_SERVER_PORT": 3}
        instance_id = "mine"
        calls = 0

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            type(self).calls += 1
            return backend_mod.HealthSnapshot(True, "other", {"MAIN_SERVER_PORT": "main"}, ())

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return False

        @property
        def exit_code(self):
            return None

    backend = Foreign()
    result = backend_mod.wait_until_ready(
        backend,
        _config(tmp_path, startup=StartupConfig(timeout_seconds=1, slow_seconds=1)),
    )

    assert result.ready is False
    assert backend.calls > 1


def test_wait_stops_when_the_caller_cancels(tmp_path: Path) -> None:
    class Alive:
        ports: dict = {}

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return False

        @property
        def exit_code(self):
            return None

    started = time.monotonic()
    result = backend_mod.wait_until_ready(Alive(), _config(tmp_path), should_stop=lambda: True)

    assert result.ready is False
    assert "取消" in result.reason
    assert time.monotonic() - started < 5


def test_runtime_record_is_read_and_validated(tmp_path: Path) -> None:
    record = tmp_path / "launcher.json"
    record.write_text(
        json.dumps(
            {
                "app": "N.E.K.O",
                "instance_id": "abc",
                "state": "ready",
                "ports": {"MAIN_SERVER_PORT": 48911},
                "pid": 123,
            }
        ),
        encoding="utf-8",
    )

    parsed = backend_mod.read_runtime_record(record)

    assert parsed is not None
    assert parsed.instance_id == "abc"
    assert parsed.ports["MAIN_SERVER_PORT"] == 48911

    record.write_text('{"app": "not-neko"}', encoding="utf-8")
    assert backend_mod.read_runtime_record(record) is None


def test_runtime_record_path_matches_the_backend_writer() -> None:
    from utils.single_instance import record_path

    assert backend_mod.runtime_record_path() == record_path()


# --------------------------------------------------------------------------- #
# Failure diagnostics
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("ModuleNotFoundError: No module named 'x'", "依赖缺失"),
        ("[WinError 10048] address already in use", "端口被占用"),
        ("PermissionError: [WinError 5] Access is denied", "权限不足"),
        ("fatal: not a git repository", "仓库路径不对"),
        ("something unexpected", "未归类"),
    ],
)
def test_failure_classification(text: str, needle: str) -> None:
    assert needle in classify(text)


def test_diagnostics_report_contains_the_essentials(tmp_path: Path) -> None:
    report = diagnostics_report(
        failure=build_failure("boom", exit_code=3, log_tail=("line",)),
        repo=tmp_path,
        branch="main",
        head="abc123def456",
        config_path=tmp_path / "dev_launcher.toml",
        log_text="[00:00:00] line",
        ports=(),
    )

    assert "诊断报告" in report
    assert "abc123def456" in report
    assert "boom" in report
    assert "[00:00:00] line" in report


# --------------------------------------------------------------------------- #
# CLI exit codes
# --------------------------------------------------------------------------- #


def test_cli_returns_2_for_a_bad_repository(tmp_path: Path, capsys) -> None:
    from scripts.dev_launcher import __main__ as cli

    config = _config(tmp_path)
    bus = LogBus()

    assert cli.run_once(config, bus, dry_run=True) == 2

# --------------------------------------------------------------------------- #
# State file location (round-3 review item 1)
# --------------------------------------------------------------------------- #


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_repository_gitignore_covers_the_launcher_state_file() -> None:
    text = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")

    assert "/dev_launcher.toml" in text
    assert "/dev_launcher.state.json" in text
    assert "/dev_launcher.state.json.tmp" in text


def test_state_path_prefers_the_configured_path(tmp_path: Path) -> None:
    from scripts.dev_launcher.state import state_path

    config = _config(tmp_path, state_path=tmp_path / "custom" / "state.json")
    assert state_path(config) == tmp_path / "custom" / "state.json"


def test_state_is_a_noop_without_any_path(tmp_path: Path) -> None:
    from scripts.dev_launcher.state import state_path

    config = _config(tmp_path)  # neither state_path nor config_path
    assert state_path(config) is None
    LaunchState(deps_pending=True).save(None)
    assert LaunchState.load(None).deps_pending is False


def test_saving_state_next_to_the_config_does_not_dirty_the_checkout(tmp_path: Path) -> None:
    from scripts.dev_launcher.state import state_path

    _seed_, work = _seed(tmp_path)
    (work / ".gitignore").write_text(
        "/dev_launcher.toml\n/dev_launcher.state.json\n/dev_launcher.state.json.tmp\n",
        encoding="utf-8",
    )
    _commit_all(work, "ignore launcher state")
    config = _config(work, config_path=work / "dev_launcher.toml")

    LaunchState(deps_pending=True).save(state_path(config))

    assert gitops.workspace_is_dirty(work) is False
    # The dirty check itself must keep seeing real user edits.
    (work / "README.md").write_text("user change\n", encoding="utf-8")
    assert gitops.workspace_is_dirty(work) is True


# --------------------------------------------------------------------------- #
# update.remote guard (round-3 review item 2)
# --------------------------------------------------------------------------- #


def test_remote_must_be_origin(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text('[repo]\npath = "x"\n[update]\nremote = "fork"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="update.remote"):
        load_config(path)


def test_remote_defaults_to_origin(tmp_path: Path) -> None:
    path = tmp_path / "ok.toml"
    path.write_text('[repo]\npath = "x"\n', encoding="utf-8")

    assert load_config(path).update.remote == "origin"


# --------------------------------------------------------------------------- #
# Ctrl+C during the whole run (round-3 review item 3)
# --------------------------------------------------------------------------- #


def test_run_once_stops_everything_on_ctrl_c(tmp_path: Path, monkeypatch) -> None:
    from scripts.dev_launcher import __main__ as cli

    calls: list[str] = []

    def interrupted(self, *, dry_run=False):
        raise KeyboardInterrupt

    monkeypatch.setattr(Pipeline, "run", interrupted)
    monkeypatch.setattr(Pipeline, "stop_backend", lambda self: calls.append("backend"))
    monkeypatch.setattr(Pipeline, "stop_dev_servers", lambda self: calls.append("servers"))

    assert cli.run_once(_config(tmp_path), LogBus(), dry_run=False) == 130
    assert calls == ["backend", "servers"]


def test_dev_servers_started_before_an_interrupt_are_registered(tmp_path: Path, monkeypatch) -> None:
    _seed_, work = _seed(tmp_path)
    started: list[frontend_mod.DevServer] = []

    class FakeProcess:
        pid = 1
        returncode = None

        def poll(self):
            return None

    def fake_start(config, bus, *, dry_run, changed_paths=(), pending=None, on_started=None, on_deps_result=None, **_kwargs):
        server = frontend_mod.DevServer("plugin-manager", 5173, FakeProcess(), __import__("collections").deque())
        started.append(server)
        if on_started is not None:
            on_started(server)
        raise KeyboardInterrupt

    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    _ready_backend_stubs(monkeypatch)
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    pipeline = Pipeline(config, LogBus(), state=LaunchState())

    with pytest.raises(KeyboardInterrupt):
        pipeline.run(dry_run=False)

    assert pipeline.dev_servers == started


# --------------------------------------------------------------------------- #
# npm install freshness (round-3 review item 4)
# --------------------------------------------------------------------------- #


def test_node_dependencies_stale_only_follows_the_project_lockfiles() -> None:
    project = "frontend/plugin-manager"

    assert frontend_mod.node_dependencies_stale([f"{project}/package-lock.json"], project) is True
    assert frontend_mod.node_dependencies_stale([f"{project}/package.json"], project) is True
    assert frontend_mod.node_dependencies_stale(["frontend/react-neko-chat/package.json"], project) is False
    assert frontend_mod.node_dependencies_stale([], project) is False


def test_existing_node_modules_are_reused_without_running_npm(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "plugin-manager"
    (project / "node_modules").mkdir(parents=True)

    def explode(*_args, **_kwargs):
        raise AssertionError("npm must not run when node_modules is already complete")

    monkeypatch.setattr(frontend_mod.subprocess, "run", explode)

    assert frontend_mod.ensure_node_dependencies(project, LogBus(), timeout=10) is True


def test_changed_lockfile_forces_a_reinstall(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "plugin-manager"
    (project / "node_modules").mkdir(parents=True)
    (project / "package-lock.json").write_text("{}", encoding="utf-8")
    calls: list[list[str]] = []

    class Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod.subprocess, "run", lambda command, **kwargs: calls.append(command) or Completed())

    assert frontend_mod.ensure_node_dependencies(project, LogBus(), timeout=10, reinstall=True) is True
    assert calls and calls[0][-1] == "ci"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_npm_ci_handles_non_utf8_output(tmp_path: Path, monkeypatch, exit_code: int) -> None:
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    real_run = subprocess.run

    def run_gbk_output(command, **kwargs):
        assert command == ["npm", "ci"]
        output = "不是内部或外部命令".encode("gbk")
        return real_run(
            [sys.executable, "-c", f"import sys; sys.stderr.buffer.write({output!r}); sys.exit({exit_code})"],
            **kwargs,
        )

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod.subprocess, "run", run_gbk_output)
    bus = LogBus()

    assert frontend_mod.ensure_node_dependencies(tmp_path, bus, timeout=10) is (exit_code == 0)
    if exit_code != 0:
        assert "前端依赖安装失败（exit 1）" in bus.text()
        assert "\ufffd" in bus.text()


def test_failed_install_is_remembered_for_the_next_run(tmp_path: Path, monkeypatch) -> None:
    _seed_, work = _seed(tmp_path)
    pipeline = Pipeline(_config(work), LogBus(), state=LaunchState())

    pipeline._record_deps_result("frontend/plugin-manager", False)
    assert pipeline._state.node_deps_pending == {"frontend/plugin-manager": True}

    pipeline._record_deps_result("frontend/plugin-manager", True)
    assert pipeline._state.node_deps_pending == {}


def test_state_file_without_node_pending_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "dev_launcher.state.json"
    path.write_text('{"deps_pending": true, "frontend_pending": false}', encoding="utf-8")

    state = LaunchState.load(path)

    assert state.deps_pending is True
    assert state.node_deps_pending == {}


# --------------------------------------------------------------------------- #
# dev mode builds missing outputs (round-3 review item 5)
# --------------------------------------------------------------------------- #


def _dev_config(work: Path) -> LauncherConfig:
    return _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )


def test_dev_mode_builds_when_outputs_are_missing(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    builds: list[bool] = []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: True)
    monkeypatch.setattr(frontend_mod, "build_frontend", lambda config, bus, *, dry_run: builds.append(True) or True)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="x", ports={"MAIN_SERVER_PORT": 1}),
    )

    Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert builds == [True]


def test_dev_mode_skips_the_build_when_outputs_exist(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    builds: list[bool] = []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "build_frontend", lambda config, bus, *, dry_run: builds.append(True) or True)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="x", ports={"MAIN_SERVER_PORT": 1}),
    )

    Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert builds == []


# --------------------------------------------------------------------------- #
# degraded frontend (round-3 review item 6)
# --------------------------------------------------------------------------- #


def test_failed_build_with_missing_outputs_marks_degraded(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    missing = {"value": True}

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: missing["value"])
    monkeypatch.setattr(frontend_mod, "build_frontend", lambda config, bus, *, dry_run: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)

    state = LaunchState()
    result = Pipeline(_config(work), LogBus(), state=state).run(dry_run=False)

    assert result.report.frontend_degraded is True
    assert state.frontend_pending is True


def test_failed_build_with_existing_outputs_is_not_degraded(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "frontend_files_changed", lambda paths: True)
    monkeypatch.setattr(frontend_mod, "build_frontend", lambda config, bus, *, dry_run: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)

    state = LaunchState()
    result = Pipeline(_config(work), LogBus(), state=state).run(dry_run=False)

    assert result.report.frontend_degraded is False
    assert state.frontend_pending is True


# --------------------------------------------------------------------------- #
# startup_ready still needs health (round-3 review item 7)
# --------------------------------------------------------------------------- #


def test_ready_event_without_healthy_services_does_not_succeed(tmp_path: Path) -> None:
    class EventOnly:
        ports = {"MAIN_SERVER_PORT": 1, "MEMORY_SERVER_PORT": 2, "TOOL_SERVER_PORT": 3}
        instance_id = "inst"

        def saw_ready_event(self) -> bool:
            return True

        def healthy(self):
            return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return False

        @property
        def exit_code(self):
            return None

    result = backend_mod.wait_until_ready(
        EventOnly(),
        _config(tmp_path, startup=StartupConfig(timeout_seconds=1, slow_seconds=1)),
    )

    assert result.ready is False


def test_ready_event_with_healthy_services_succeeds_immediately(tmp_path: Path) -> None:
    class Both:
        ports = {"MAIN_SERVER_PORT": 1, "MEMORY_SERVER_PORT": 2, "TOOL_SERVER_PORT": 3}
        instance_id = "inst"

        def saw_ready_event(self) -> bool:
            return True

        def healthy(self):
            return backend_mod.HealthSnapshot(True, "inst", {"MAIN_SERVER_PORT": "main"}, ())

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return False

        @property
        def exit_code(self):
            return None

    result = backend_mod.wait_until_ready(Both(), _config(tmp_path))

    assert result.ready is True
    assert result.reason == "startup_ready"


# --------------------------------------------------------------------------- #
# attached / no-launch skip dev servers (round-3 review items 8, 9)
# --------------------------------------------------------------------------- #


def test_attached_backend_does_not_start_dev_servers(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    starts: list[bool] = []

    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: starts.append(True) or [])
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(True, "inst", {"MAIN_SERVER_PORT": "main"}, ()),
    )

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert result.report.attached is True
    assert starts == []


def test_disabled_launch_does_not_start_dev_servers(tmp_path: Path, monkeypatch, official_origin) -> None:
    _seed_, work = _seed(tmp_path)
    starts: list[bool] = []

    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: starts.append(True) or [])
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=False),
    )

    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert starts == []


# --------------------------------------------------------------------------- #
# Work owed by an update is recorded before the step can be skipped
# (round-4 review item 1, round-5 review item 3)
# --------------------------------------------------------------------------- #


def _ready_backend_stubs(monkeypatch) -> None:
    """Make the pipeline reach the dev-server step without a real backend."""
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(
            ready=True, instance_id="x", ports={"MAIN_SERVER_PORT": 1}
        ),
    )


def test_static_frontend_change_ignores_the_dev_server_projects() -> None:
    projects = ("frontend/plugin-manager",)

    assert frontend_mod.static_frontend_changed(["frontend/react-neko-chat/src/a.tsx"], projects) is True
    assert frontend_mod.static_frontend_changed(["frontend/plugin-manager/src/a.ts"], projects) is False
    assert frontend_mod.static_frontend_changed(["frontend/plugin-manager/package-lock.json"], projects) is False
    assert frontend_mod.static_frontend_changed(["templates/index.html"], projects) is False
    assert frontend_mod.static_frontend_changed(["build_frontend.bat"], projects) is True
    assert frontend_mod.static_frontend_changed([], projects) is False


@pytest.mark.usefixtures("official_origin")
def test_lockfile_pulled_while_reusing_the_backend_is_still_reinstalled(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression: reusing the backend returned before any retry flag was written."""
    seed, work = _seed(tmp_path)
    project = seed / "frontend" / "plugin-manager"
    project.mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    (project / "package-lock.json").write_text("{}", encoding="utf-8")
    _commit_all(seed, "add plugin-manager")
    _git(seed, "push", "origin", "main")

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(True, "inst", {"MAIN_SERVER_PORT": "main"}, ()),
    )
    state_file = tmp_path / "launcher.state.json"
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
        state_path=state_file,
    )

    first = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert first.report.attached is True
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["node_deps_pending"] == {"frontend/plugin-manager": True}

    # The next launch pulls nothing, so only the saved flag can still force npm ci.
    seen: dict[str, object] = {}

    def fake_start(config, bus, *, dry_run, changed_paths=(), pending=None, on_started=None, on_deps_result=None, **_kwargs):
        seen["changed"] = list(changed_paths)
        seen["pending"] = dict(pending or {})
        return []

    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    _ready_backend_stubs(monkeypatch)

    Pipeline(config, LogBus(), state=LaunchState.load(state_file)).run(dry_run=False)

    assert seen["changed"] == []
    assert seen["pending"] == {"frontend/plugin-manager": True}


@pytest.mark.usefixtures("official_origin")
def test_dependency_sync_is_recorded_before_uv_sync_runs(tmp_path: Path, monkeypatch) -> None:
    """Regression: Ctrl+C during uv sync used to leave no retry flag behind."""
    seed, work = _seed(tmp_path)
    (seed / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    _commit_all(seed, "add pyproject")
    _git(seed, "push", "origin", "main")

    state_file = tmp_path / "launcher.state.json"
    config = _config(work, state_path=state_file)

    def interrupted(config, bus, *, dry_run):
        raise KeyboardInterrupt

    monkeypatch.setattr(frontend_mod, "sync_dependencies", interrupted)
    with pytest.raises(KeyboardInterrupt):
        Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert json.loads(state_file.read_text(encoding="utf-8"))["deps_pending"] is True


@pytest.mark.usefixtures("official_origin")
def test_frontend_build_is_recorded_before_it_runs(tmp_path: Path, monkeypatch) -> None:
    seed, work = _seed(tmp_path)
    chat = seed / "frontend" / "react-neko-chat" / "src"
    chat.mkdir(parents=True)
    (chat / "window.tsx").write_text("// v2\n", encoding="utf-8")
    _commit_all(seed, "chat change")
    _git(seed, "push", "origin", "main")

    state_file = tmp_path / "launcher.state.json"
    config = _config(work, state_path=state_file)

    def interrupted(config, bus, *, dry_run):
        raise KeyboardInterrupt

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "build_frontend", interrupted)
    with pytest.raises(KeyboardInterrupt):
        Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert json.loads(state_file.read_text(encoding="utf-8"))["frontend_pending"] is True


# --------------------------------------------------------------------------- #
# dev mode rebuilds the frontends it does not serve (round-4 review item 2)
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_rebuilds_a_changed_static_frontend(tmp_path: Path, monkeypatch) -> None:
    seed, work = _seed(tmp_path)
    chat = seed / "frontend" / "react-neko-chat" / "src"
    chat.mkdir(parents=True)
    (chat / "window.tsx").write_text("// v2\n", encoding="utf-8")
    _commit_all(seed, "chat change")
    _git(seed, "push", "origin", "main")

    builds: list[bool] = []
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod, "build_frontend", lambda config, bus, *, dry_run: builds.append(True) or True
    )
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    _ready_backend_stubs(monkeypatch)

    Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert builds == [True]


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_does_not_rebuild_for_a_dev_server_project_change(tmp_path: Path, monkeypatch) -> None:
    seed, work = _seed(tmp_path)
    project = seed / "frontend" / "plugin-manager"
    (project / "src").mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    (project / "src" / "main.ts").write_text("// v2\n", encoding="utf-8")
    _commit_all(seed, "plugin-manager change")
    _git(seed, "push", "origin", "main")

    builds: list[bool] = []
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod, "build_frontend", lambda config, bus, *, dry_run: builds.append(True) or True
    )
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    _ready_backend_stubs(monkeypatch)

    Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert builds == []


# --------------------------------------------------------------------------- #
# dev server process lifetime (round-5 review items 1 and 2)
# --------------------------------------------------------------------------- #


def _npm_project(repo: Path) -> Path:
    project = repo / "frontend" / "plugin-manager"
    (project / "node_modules").mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    return project


def test_occupied_port_is_not_accepted_as_a_ready_dev_server(tmp_path: Path, monkeypatch) -> None:
    """Regression: any listener satisfied the wait loop, so an occupied port "succeeded"."""
    _npm_project(tmp_path)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])

    def explode(*_args, **_kwargs):
        raise AssertionError("npm must not be spawned on a port someone else owns")

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod.subprocess, "Popen", explode)
    config = _config(
        tmp_path,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",), dev_port=port),
    )
    try:
        servers = frontend_mod.start_dev_servers(config, LogBus(), dry_run=False)
    finally:
        listener.close()

    assert servers == []


def test_a_failure_after_spawn_still_stops_the_process(tmp_path: Path, monkeypatch) -> None:
    """Regression: the output thread started outside the cleanup boundary."""
    _npm_project(tmp_path)
    terminated: list[int] = []

    class FakeProcess:
        pid = 4321
        returncode = None

        def poll(self):
            return None

    class ExplodingThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("cannot start a new thread")

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod.subprocess, "Popen", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(frontend_mod.threading, "Thread", ExplodingThread)
    monkeypatch.setattr(frontend_mod, "_port_open", lambda port, timeout=0.4: False)
    monkeypatch.setattr(
        frontend_mod, "terminate_process_tree", lambda process, **k: terminated.append(process.pid)
    )
    config = _config(
        tmp_path, frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",))
    )

    with pytest.raises(RuntimeError, match="cannot start a new thread"):
        frontend_mod.start_dev_servers(config, LogBus(), dry_run=False)

    assert terminated == [4321]


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX only")
def test_terminate_stops_the_whole_process_group(tmp_path: Path) -> None:
    """npm runs the script through a shell; the listener is a grandchild of our process."""
    script = tmp_path / "spawner.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    )
    assert process.stdout is not None
    grandchild = int(process.stdout.readline().strip())
    try:
        frontend_mod.terminate_process_tree(process, timeout=10)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and _pid_alive(grandchild):
            time.sleep(0.1)
        assert _pid_alive(grandchild) is False
    finally:
        process.stdout.close()
        if _pid_alive(grandchild):
            os.kill(grandchild, 9)


def _pid_alive(pid: int) -> bool:
    if sys.platform.startswith("linux"):
        # A zombie still answers signal 0 but is not running. Its parent (PID 1 in
        # a container) may never reap it, so the wait below would time out.
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        try:
            state = stat.rsplit(")", 1)[1].split()[0]
        except (IndexError, ValueError):
            return False
        return state != "Z"
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# --------------------------------------------------------------------------- #
# cleanup covers every exit, not just Ctrl+C (round-4 CodeRabbit follow-up)
# --------------------------------------------------------------------------- #


def test_run_once_stops_everything_on_a_plain_failure(tmp_path: Path, monkeypatch) -> None:
    from scripts.dev_launcher import __main__ as cli

    calls: list[str] = []

    def exploding(self, *, dry_run=False):
        raise RuntimeError("boom")

    monkeypatch.setattr(Pipeline, "run", exploding)
    monkeypatch.setattr(Pipeline, "stop_backend", lambda self: calls.append("backend"))
    monkeypatch.setattr(Pipeline, "stop_dev_servers", lambda self: calls.append("servers"))

    with pytest.raises(RuntimeError, match="boom"):
        cli.run_once(_config(tmp_path), LogBus(), dry_run=False)

    assert calls == ["backend", "servers"]


# --------------------------------------------------------------------------- #
# Cancelling during the pull still records what it owes (round-6 review item 1)
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("official_origin")
def test_cancel_after_the_pull_still_records_the_work_it_owes(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression: cancelling right after update_checkout dropped the pulled work."""
    _seed_, work = _seed(tmp_path)
    package = work / "frontend" / "plugin-manager" / "package.json"
    package.parent.mkdir(parents=True)
    package.write_text("{}", encoding="utf-8")
    state_file = tmp_path / "launcher.state.json"
    config = _config(work, state_path=state_file)
    pipeline = Pipeline(config, LogBus(), state=LaunchState())

    def cancelling_update(config, bus, *, dry_run, on_progress=None):
        # update_checkout does not watch the cancel flag: the fast-forward completes.
        pipeline.cancel()
        return gitops.UpdateOutcome(
            updated=True, before="a" * 40, after="b" * 40, route="direct origin"
        )

    def explode(*_args, **_kwargs):
        raise AssertionError("a cancelled run must not sync dependencies or build")

    monkeypatch.setattr(gitops, "update_checkout", cancelling_update)
    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["uv.lock", "frontend/plugin-manager/package-lock.json"],
    )
    monkeypatch.setattr(frontend_mod, "sync_dependencies", explode)
    monkeypatch.setattr(frontend_mod, "build_frontend", explode)

    result = pipeline.run(dry_run=False)

    assert result.kind == "cancelled"
    saved = LaunchState.load(state_file)
    assert saved.deps_pending is True
    assert saved.node_deps_pending == {"frontend/plugin-manager": True}


# --------------------------------------------------------------------------- #
# SIGTERM / SIGHUP take the Ctrl+C path (round-6 review item 2)
# --------------------------------------------------------------------------- #


def test_posix_branch_routes_termination_signals_to_the_interrupt_handler(monkeypatch) -> None:
    from scripts.dev_launcher import __main__ as cli

    installed: dict[int, object] = {}
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr(
        cli.signal, "signal", lambda signum, handler: installed.setdefault(signum, handler)
    )

    restore = cli.install_termination_handlers()
    try:
        assert installed[signal.SIGTERM] is cli._raise_interrupt
        if hasattr(signal, "SIGHUP"):
            assert installed[signal.SIGHUP] is cli._raise_interrupt
    finally:
        restore()


def test_termination_handlers_do_nothing_on_windows(monkeypatch) -> None:
    from scripts.dev_launcher import __main__ as cli

    installed: dict[int, object] = {}
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(
        cli.signal, "signal", lambda signum, handler: installed.setdefault(signum, handler)
    )

    restore = cli.install_termination_handlers()
    restore()  # must be a harmless no-op

    assert installed == {}


def _probe_termination_signals(tmp_path: Path, *signals: str) -> list[str]:
    stdout = _run_launcher_probe(
        tmp_path,
        """
        import os
        import signal
        import sys
        from scripts.dev_launcher import __main__ as cli

        first, *during_cleanup = [getattr(signal, name) for name in sys.argv[1:]]
        # A signal without the launcher handler can terminate this child, never pytest.
        for signum in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, signal.SIG_DFL)
        restore = cli.install_termination_handlers()
        try:
            try:
                os.kill(os.getpid(), first)
            except KeyboardInterrupt:
                print("caught KeyboardInterrupt", flush=True)
                for signum in during_cleanup:
                    os.kill(os.getpid(), signum)
                if during_cleanup:
                    print("cleanup survived", flush=True)
            else:
                raise AssertionError("termination signal was not routed to KeyboardInterrupt")
        finally:
            restore()
        """,
        *signals,
    )
    return stdout.splitlines()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only")
@pytest.mark.parametrize("signame", ["SIGTERM", "SIGHUP"])
def test_termination_signals_raise_keyboard_interrupt(tmp_path: Path, signame: str) -> None:
    assert "caught KeyboardInterrupt" in _probe_termination_signals(tmp_path, signame)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only")
def test_restoring_puts_the_previous_handlers_back() -> None:
    from scripts.dev_launcher import __main__ as cli

    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    restore = None
    try:
        restore = cli.install_termination_handlers()
        assert signal.getsignal(signal.SIGTERM) is cli._raise_interrupt

        restore()
        restore = None

        assert signal.getsignal(signal.SIGTERM) is not cli._raise_interrupt
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    finally:
        if restore is not None:
            restore()
        signal.signal(signal.SIGTERM, previous)


def test_the_interrupt_handler_blinds_further_signals(monkeypatch) -> None:
    """Closing a terminal sends SIGHUP twice; the second must not interrupt cleanup."""
    from scripts.dev_launcher import __main__ as cli

    installed: dict[int, object] = {}
    monkeypatch.setattr(
        cli.signal, "signal", lambda signum, handler: installed.setdefault(signum, handler)
    )

    with pytest.raises(KeyboardInterrupt):
        cli._raise_interrupt(signal.SIGTERM, None)

    assert installed[signal.SIGTERM] == cli.signal.SIG_IGN
    if hasattr(signal, "SIGHUP"):
        assert installed[signal.SIGHUP] == cli.signal.SIG_IGN


def test_install_skips_a_signal_that_is_already_ignored(monkeypatch) -> None:
    """Under nohup the signal is already SIG_IGN; taking it over would defeat nohup."""
    from scripts.dev_launcher import __main__ as cli

    installed: dict[int, object] = {}
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr(
        cli.signal, "signal", lambda signum, handler: installed.setdefault(signum, handler)
    )
    monkeypatch.setattr(cli.signal, "getsignal", lambda signum: cli.signal.SIG_IGN)

    restore = cli.install_termination_handlers()
    restore()

    assert installed == {}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only")
def test_a_second_signal_cannot_interrupt_the_cleanup(tmp_path: Path) -> None:
    # Both follow-up signals must be ignored after the first interrupts startup.
    lines = _probe_termination_signals(tmp_path, "SIGHUP", "SIGHUP", "SIGTERM")
    assert lines[-2:] == ["caught KeyboardInterrupt", "cleanup survived"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only")
def test_an_already_ignored_signal_is_left_alone() -> None:
    from scripts.dev_launcher import __main__ as cli

    old_hup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    old_term = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    restore = None
    try:
        restore = cli.install_termination_handlers()
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
        assert signal.getsignal(signal.SIGTERM) is cli._raise_interrupt

        restore()
        restore = None
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        if restore is not None:
            restore()
        signal.signal(signal.SIGHUP, old_hup)
        signal.signal(signal.SIGTERM, old_term)



# --------------------------------------------------------------------------- #
# The port probe must see an IPv6-only listener (round-6 review item 3)
# --------------------------------------------------------------------------- #


def _ipv6_loopback_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM):
            return True
    except OSError:
        return False


def test_port_probe_sees_an_ipv6_only_listener() -> None:
    """vite runs under `localhost`, which on macOS often binds ::1 only."""
    listener = None
    try:
        listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        listener.bind(("::1", 0))
        listener.listen(1)
    except OSError:
        # No IPv6 stack, or no ::1: nothing to assert on this machine.
        if listener is not None:
            listener.close()
        pytest.skip("IPv6 loopback unavailable")
    port = int(listener.getsockname()[1])
    try:
        assert frontend_mod._port_open(port) is True
    finally:
        listener.close()


def test_port_probe_sees_an_ipv4_listener() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])
    try:
        assert frontend_mod._port_open(port) is True
    finally:
        listener.close()


def test_port_probe_is_false_for_a_closed_port() -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = int(probe.getsockname()[1])
    probe.close()

    if _ipv6_loopback_available():
        # The probe checks both stacks: only skip when nobody claims ::1 either.
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe6:
                probe6.bind(("::1", port))
        except OSError:
            pytest.skip("port also in use on ::1")

    assert frontend_mod._port_open(port) is False



# --------------------------------------------------------------------------- #
# Shutdown must survive a dead terminal (round-7 review item 1)
# --------------------------------------------------------------------------- #


class _DeadStdout:
    """A stdout whose terminal is gone: every write/flush raises EIO."""

    def write(self, text: str) -> int:
        raise OSError(5, "Input/output error")

    def flush(self) -> None:
        raise OSError(5, "Input/output error")


def test_log_bus_survives_a_terminal_that_is_already_gone(monkeypatch) -> None:
    seen: list[str] = []
    bus = LogBus()
    bus.set_sink(seen.append)
    monkeypatch.setattr(sys, "stdout", _DeadStdout())

    bus.write("x")  # must not raise

    assert any(line.endswith("x") for line in bus.tail())
    assert len(seen) == 1
    assert seen[0].endswith("x")


def test_run_once_still_stops_everything_when_the_terminal_is_gone(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression: the first line of the Ctrl+C branch used to raise OSError."""
    from scripts.dev_launcher import __main__ as cli

    calls: list[str] = []

    class FakePipeline:
        def __init__(self, config, bus):
            pass

        def run(self, *, dry_run=False):
            raise KeyboardInterrupt

        def stop_all(self):
            calls.append("stop_all")

    monkeypatch.setattr(cli, "Pipeline", FakePipeline)
    monkeypatch.setattr(sys, "stdout", _DeadStdout())

    assert cli.run_once(_config(tmp_path), LogBus(), dry_run=False) == 130
    assert calls == ["stop_all"]


# --------------------------------------------------------------------------- #
# build mode installs stale node dependencies before building (round-7 item 3)
# --------------------------------------------------------------------------- #


def _build_mode_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout with a plugin-manager project and a state file path."""
    _seed_, work = _seed(tmp_path)
    project = work / "frontend" / "plugin-manager"
    project.mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    return work, tmp_path / "launcher.state.json"


@pytest.mark.usefixtures("official_origin")
def test_build_mode_installs_changed_dependencies_before_building(
    tmp_path: Path, monkeypatch
) -> None:
    work, state_file = _build_mode_repo(tmp_path)
    calls: list[tuple] = []

    def fake_install(directory, bus, *, timeout, reinstall=False):
        calls.append(("install", directory.name))
        return True

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/package-lock.json"],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    Pipeline(_config(work, state_path=state_file), LogBus(), state=LaunchState()).run(
        dry_run=False
    )

    assert calls == [("install", "plugin-manager"), ("build",)]
    assert "frontend/plugin-manager" not in LaunchState.load(state_file).node_deps_pending


@pytest.mark.usefixtures("official_origin")
def test_a_failed_dependency_install_skips_the_build(tmp_path: Path, monkeypatch) -> None:
    work, state_file = _build_mode_repo(tmp_path)
    calls: list[tuple] = []

    def fake_install(directory, bus, *, timeout, reinstall=False):
        calls.append(("install", directory.name))
        return False

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/package-lock.json"],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    Pipeline(_config(work, state_path=state_file), LogBus(), state=LaunchState()).run(
        dry_run=False
    )

    assert calls == [("install", "plugin-manager")]
    saved = LaunchState.load(state_file)
    assert saved.node_deps_pending == {"frontend/plugin-manager": True}
    assert saved.frontend_pending is True


@pytest.mark.usefixtures("official_origin")
def test_build_mode_does_not_install_when_no_dependency_changed(
    tmp_path: Path, monkeypatch
) -> None:
    work, state_file = _build_mode_repo(tmp_path)
    calls: list[tuple] = []

    def fake_install(*_args, **_kwargs):
        raise AssertionError("no dependency changed, so npm must not run")

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/src/App.tsx"],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    Pipeline(_config(work, state_path=state_file), LogBus(), state=LaunchState()).run(
        dry_run=False
    )

    assert calls == [("build",)]


@pytest.mark.usefixtures("official_origin")
def test_build_mode_dependency_scope_ignores_dev_server_config(
    tmp_path: Path, monkeypatch
) -> None:
    """Build mode must pre-install what the build compiles, not ``frontend.dev_servers``."""
    work, state_file = _build_mode_repo(tmp_path)
    chat = work / "frontend" / "react-neko-chat"
    chat.mkdir(parents=True)
    (chat / "package.json").write_text("{}", encoding="utf-8")
    calls: list[tuple] = []

    def fake_install(directory, bus, *, timeout, reinstall=False):
        calls.append(("install", directory.name))
        return True

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/package-lock.json"],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    config = _config(
        work,
        frontend=FrontendConfig(mode="build", dev_servers=("react-neko-chat",)),
        state_path=state_file,
    )
    Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert calls == [("install", "plugin-manager"), ("build",)]
    assert "frontend/plugin-manager" not in LaunchState.load(state_file).node_deps_pending


@pytest.mark.usefixtures("official_origin")
def test_build_mode_drops_departed_projects_from_node_deps_pending(
    tmp_path: Path, monkeypatch
) -> None:
    """A removed project in ``node_deps_pending`` must be pruned instead of blocking builds."""
    work, state_file = _build_mode_repo(tmp_path)
    initial = LaunchState(frontend_pending=True, node_deps_pending={"frontend/ghost": True})
    initial.save(state_file)
    calls: list[tuple] = []

    def fake_install(*_args, **_kwargs):
        raise AssertionError("departed project must not trigger npm install")

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(gitops, "changed_paths", lambda repo, before, after: [])
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    Pipeline(_config(work, state_path=state_file), LogBus()).run(dry_run=False)

    assert calls == [("build",)]
    saved = LaunchState.load(state_file)
    assert "frontend/ghost" not in saved.node_deps_pending
    assert saved.frontend_pending is False


@pytest.mark.usefixtures("official_origin")
def test_build_mode_persists_build_obligation_before_clearing_node_deps_pending(
    tmp_path: Path, monkeypatch
) -> None:
    """If the build is interrupted after npm ci, the next run must still owe a build."""
    work, state_file = _build_mode_repo(tmp_path)
    LaunchState(
        frontend_pending=False,
        node_deps_pending={"frontend/plugin-manager": True},
    ).save(state_file)

    def fake_install(directory, bus, *, timeout, reinstall=False):
        return True

    def interrupted_build(config, bus, *, dry_run):
        raise KeyboardInterrupt

    monkeypatch.setattr(gitops, "changed_paths", lambda repo, before, after: [])
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", interrupted_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)

    with pytest.raises(KeyboardInterrupt):
        Pipeline(_config(work, state_path=state_file), LogBus()).run(dry_run=False)

    saved = LaunchState.load(state_file)
    assert saved.node_deps_pending == {}
    assert saved.frontend_pending is True









# --------------------------------------------------------------------------- #
# A failed uv sync carries over into the launch command (round-9 item 1)
# --------------------------------------------------------------------------- #


def test_without_implicit_sync_only_touches_uv_run() -> None:
    from scripts.dev_launcher.config import DEFAULT_LAUNCH_COMMAND, without_implicit_sync

    assert without_implicit_sync(DEFAULT_LAUNCH_COMMAND) == (
        "uv", "run", "--no-sync", "python", "launcher.py"
    )
    already = ("uv", "run", "--no-sync", "python", "launcher.py")
    assert without_implicit_sync(already) == already
    assert without_implicit_sync(("python", "launcher.py")) == ("python", "launcher.py")


def _launched_command(tmp_path: Path, monkeypatch, *, synced: bool) -> tuple[str, ...]:
    """Run the pipeline with a pending uv sync and return the command it would spawn."""
    _seed_, work = _seed(tmp_path)
    launched: list[tuple[str, ...]] = []

    monkeypatch.setattr(frontend_mod, "sync_dependencies", lambda config, bus, *, dry_run: synced)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(
        backend_mod.Backend, "spawn", lambda self: launched.append(self.config.launch.command)
    )
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="x", ports={}),
    )
    config = _config(work, launch=LaunchConfig(enabled=True))

    Pipeline(config, LogBus(), state=LaunchState(deps_pending=True)).run(dry_run=False)

    assert len(launched) == 1
    return launched[0]


@pytest.mark.usefixtures("official_origin")
def test_failed_sync_launches_without_an_implicit_sync(tmp_path: Path, monkeypatch) -> None:
    command = _launched_command(tmp_path, monkeypatch, synced=False)

    assert command == ("uv", "run", "--no-sync", "python", "launcher.py")


@pytest.mark.usefixtures("official_origin")
def test_successful_sync_keeps_the_configured_command(tmp_path: Path, monkeypatch) -> None:
    command = _launched_command(tmp_path, monkeypatch, synced=True)

    assert command == ("uv", "run", "python", "launcher.py")


# --------------------------------------------------------------------------- #
# The npm install obligation is recorded before npm runs (round-9 item 2)
# --------------------------------------------------------------------------- #


def test_missing_node_modules_is_recorded_before_npm_runs(tmp_path: Path, monkeypatch) -> None:
    """An interrupted first install must leave a retry flag behind."""
    project = tmp_path / "frontend" / "plugin-manager"
    project.mkdir(parents=True)
    (project / "package.json").write_text("{}", encoding="utf-8")
    results: list[tuple[str, bool]] = []

    def interrupted_install(directory, bus, *, timeout, reinstall=False):
        # npm got far enough to create node_modules before being stopped.
        (directory / "node_modules").mkdir()
        raise KeyboardInterrupt

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod, "_port_open", lambda port, timeout=0.4: False)
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", interrupted_install)
    config = _config(
        tmp_path, frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",))
    )
    pending: dict[str, bool] = {}

    with pytest.raises(KeyboardInterrupt):
        frontend_mod.start_dev_servers(
            config,
            LogBus(),
            dry_run=False,
            pending=pending,
            on_deps_result=lambda name, ok: results.append((name, ok)),
        )

    assert results == [("frontend/plugin-manager", False)]
    assert pending == {"frontend/plugin-manager": True}


def test_complete_node_modules_records_nothing_before_starting(tmp_path: Path, monkeypatch) -> None:
    _npm_project(tmp_path)
    results: list[tuple[str, bool]] = []

    def stop_after_install(directory, bus, *, timeout, reinstall=False):
        raise KeyboardInterrupt

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod, "_port_open", lambda port, timeout=0.4: False)
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", stop_after_install)
    config = _config(
        tmp_path, frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",))
    )

    with pytest.raises(KeyboardInterrupt):
        frontend_mod.start_dev_servers(
            config,
            LogBus(),
            dry_run=False,
            on_deps_result=lambda name, ok: results.append((name, ok)),
        )

    assert results == []


# --------------------------------------------------------------------------- #
# The dev proxy follows the negotiated plugin-server port (round-9 item 3)
# --------------------------------------------------------------------------- #


def test_port_plan_records_the_negotiated_plugin_port(tmp_path: Path) -> None:
    import io

    backend = backend_mod.Backend(_config(tmp_path), LogBus())
    payload = {
        "event": "port_plan",
        "payload": {
            "instance_id": "inst",
            "selected": {"MAIN_SERVER_PORT": 48911},
            "internal_selected": {"USER_PLUGIN_SERVER_PORT": 48990},
        },
    }

    class FakeProcess:
        stdout = io.StringIO("NEKO_EVENT " + json.dumps(payload) + "\n")

    backend.process = FakeProcess()
    backend._pump()

    assert backend.plugin_server_port() == 48990
    assert backend.ports == {"MAIN_SERVER_PORT": 48911}


def _captured_dev_env(tmp_path: Path, monkeypatch, *, plugin_port: int | None) -> dict | None:
    """Start one dev server with a Popen stub and return the env it was given."""
    _npm_project(tmp_path)
    seen: dict[str, object] = {}

    def fake_popen(*_args, **kwargs):
        seen["env"] = kwargs.get("env")
        raise OSError("stop here")

    monkeypatch.setattr(frontend_mod.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend_mod, "_port_open", lambda port, timeout=0.4: False)
    monkeypatch.setattr(frontend_mod.subprocess, "Popen", fake_popen)
    config = _config(
        tmp_path, frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",))
    )

    frontend_mod.start_dev_servers(
        config, LogBus(), dry_run=False, plugin_server_port=plugin_port
    )

    return seen["env"]


def test_dev_server_proxies_to_the_negotiated_plugin_port(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VITE_BACKEND_URL", raising=False)

    env = _captured_dev_env(tmp_path, monkeypatch, plugin_port=48990)

    assert env is not None
    assert env["VITE_BACKEND_URL"] == "http://localhost:48990"


def test_an_explicit_backend_url_is_left_alone(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VITE_BACKEND_URL", "http://remote.example:1234")

    assert _captured_dev_env(tmp_path, monkeypatch, plugin_port=48990) is None


def test_unknown_plugin_port_keeps_the_inherited_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VITE_BACKEND_URL", raising=False)

    assert _captured_dev_env(tmp_path, monkeypatch, plugin_port=None) is None


@pytest.mark.usefixtures("official_origin")
def test_dev_servers_start_after_the_backend_negotiated_its_ports(
    tmp_path: Path, monkeypatch
) -> None:
    _seed_, work = _seed(tmp_path)
    order: list[object] = []

    def fake_wait(backend, config, **_kwargs):
        # port_plan arrives while the backend starts, before it reports ready.
        backend.internal_ports["USER_PLUGIN_SERVER_PORT"] = 48990
        order.append("ready")
        return backend_mod.ReadyResult(ready=True, instance_id="x", ports={})

    def fake_start(config, bus, *, plugin_server_port=None, **_kwargs):
        order.append(("dev", plugin_server_port))
        return []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: order.append("spawn"))
    monkeypatch.setattr(backend_mod, "wait_until_ready", fake_wait)

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert order == ["spawn", "ready", ("dev", 48990)]


# --------------------------------------------------------------------------- #
# Retry state is scoped to the checkout chosen by --repo (round-9 item 4)
# --------------------------------------------------------------------------- #


def _overrides(repo: Path | None):
    from scripts.dev_launcher import __main__ as cli

    return cli.build_parser().parse_args(["--repo", str(repo)] if repo else [])


def test_repo_override_gets_its_own_state_file(tmp_path: Path) -> None:
    from scripts.dev_launcher import __main__ as cli
    from scripts.dev_launcher.state import state_path

    home, other_a, other_b = (tmp_path / name for name in ("home", "a", "b"))
    for directory in (home, other_a, other_b):
        directory.mkdir()
    config = _config(home, config_path=home / "dev_launcher.toml")
    shared = state_path(config)

    own = state_path(cli.apply_overrides(config, _overrides(None)))
    same = state_path(cli.apply_overrides(config, _overrides(home)))
    first = state_path(cli.apply_overrides(config, _overrides(other_a)))
    second = state_path(cli.apply_overrides(config, _overrides(other_b)))

    # The config's own checkout keeps the existing file; each borrower gets its own.
    assert own == shared
    assert same == shared
    assert first != shared and second != shared and first != second
    assert first.parent == shared.parent
    assert first.name.startswith("dev_launcher.state.") and first.suffix == ".json"


def test_one_checkout_cannot_clear_another_checkouts_pending_build(tmp_path: Path) -> None:
    from scripts.dev_launcher import __main__ as cli
    from scripts.dev_launcher.state import state_path

    home, other = tmp_path / "home", tmp_path / "other"
    home.mkdir()
    other.mkdir()
    config = _config(home, config_path=home / "dev_launcher.toml")

    LaunchState(frontend_pending=True).save(state_path(config))
    LaunchState(frontend_pending=False).save(
        state_path(cli.apply_overrides(config, _overrides(other)))
    )

    assert LaunchState.load(state_path(config)).frontend_pending is True


def test_repo_scoped_state_file_does_not_dirty_the_checkout(tmp_path: Path) -> None:
    from scripts.dev_launcher.state import repo_scoped_path, state_path

    _seed_, work = _seed(tmp_path)
    lines = [
        line
        for line in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.startswith("/dev_launcher.")
    ]
    (work / ".gitignore").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _commit_all(work, "ignore launcher state")
    config = _config(work, config_path=work / "dev_launcher.toml")

    LaunchState(deps_pending=True).save(repo_scoped_path(state_path(config), tmp_path / "x"))

    assert gitops.workspace_is_dirty(work) is False


# --------------------------------------------------------------------------- #
# dev mode installs owed node dependencies before its static build (round-9)
# --------------------------------------------------------------------------- #


def _dev_build_with_reused_backend(
    tmp_path: Path, monkeypatch, *, install_ok: bool
) -> tuple[list[tuple], Path]:
    """dev mode, reused backend, a pull touching the plugin-manager lockfile and the chat."""
    work, state_file = _build_mode_repo(tmp_path)
    calls: list[tuple] = []

    def fake_install(directory, bus, *, timeout, reinstall=False):
        calls.append(("install", directory.name, reinstall))
        return install_ok

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: [
            "frontend/plugin-manager/package-lock.json",
            "frontend/react-neko-chat/src/window.tsx",
        ],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod,
        "start_dev_servers",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("reused backend: no dev server")),
    )
    monkeypatch.setattr(
        backend_mod.Backend,
        "try_attach",
        lambda self: backend_mod.HealthSnapshot(True, "inst", {"MAIN_SERVER_PORT": "main"}, ()),
    )
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
        state_path=state_file,
    )

    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.report.attached is True
    return calls, state_file


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_installs_owed_dependencies_before_the_static_build(
    tmp_path: Path, monkeypatch
) -> None:
    calls, state_file = _dev_build_with_reused_backend(tmp_path, monkeypatch, install_ok=True)

    assert calls == [("install", "plugin-manager", True), ("build",)]
    saved = LaunchState.load(state_file)
    assert saved.node_deps_pending == {}
    assert saved.frontend_pending is False


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_skips_the_static_build_when_the_install_fails(
    tmp_path: Path, monkeypatch
) -> None:
    calls, state_file = _dev_build_with_reused_backend(tmp_path, monkeypatch, install_ok=False)

    assert calls == [("install", "plugin-manager", True)]
    saved = LaunchState.load(state_file)
    assert saved.node_deps_pending == {"frontend/plugin-manager": True}
    assert saved.frontend_pending is True


# --------------------------------------------------------------------------- #
# Built-in Live2D model archives count as frontend inputs (round-11 item 2)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["build", "dev"])
def test_a_model_archive_change_alone_requires_a_build(tmp_path: Path, mode: str) -> None:
    config = _config(
        tmp_path, frontend=FrontendConfig(mode=mode, dev_servers=("plugin-manager",))
    )

    plan = Pipeline(config, LogBus(), state=LaunchState())._plan_work(["assets/yui-lolita.tar.gz"])

    assert plan.frontend is True


def test_unrelated_assets_do_not_require_a_build() -> None:
    assert frontend_mod.frontend_files_changed(["assets/readme.md"]) is False
    assert frontend_mod.frontend_files_changed(["docs/yui-lolita.tar.gz"]) is False


# --------------------------------------------------------------------------- #
# cancel() is honoured after readiness and between npm and the build (round-11)
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("official_origin")
def test_cancel_during_the_dev_server_stage_returns_cancelled(
    tmp_path: Path, monkeypatch
) -> None:
    _seed_, work = _seed(tmp_path)
    stopped: list[str] = []

    class FakeProcess:
        pid = 1
        returncode = None

        def poll(self):
            return None

    server = frontend_mod.DevServer("plugin-manager", 5173, FakeProcess(), __import__("collections").deque())

    def fake_start(config, bus, *, on_started=None, **_kwargs):
        if on_started is not None:
            on_started(server)
        return [server]

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    _ready_backend_stubs(monkeypatch)
    monkeypatch.setattr(Pipeline, "stop_backend", lambda self: stopped.append("backend"))
    monkeypatch.setattr(
        Pipeline,
        "stop_dev_servers",
        lambda self: stopped.append(("servers", [s.name for s in self.dev_servers])),
    )

    holder: dict[str, Pipeline] = {}

    def on_state(title: str, detail: str) -> None:
        if title == "启动前端 dev server":
            holder["pipeline"].cancel()

    pipeline = Pipeline(_dev_config(work), LogBus(), on_state=on_state, state=LaunchState())
    holder["pipeline"] = pipeline

    result = pipeline.run(dry_run=False)

    assert result.ok is False
    assert result.kind == "cancelled"
    assert stopped == ["backend", ("servers", ["plugin-manager"])]


@pytest.mark.usefixtures("official_origin")
@pytest.mark.parametrize("mode", ["build", "dev"])
def test_cancel_after_the_install_skips_the_build(
    tmp_path: Path, monkeypatch, mode: str
) -> None:
    work, state_file = _build_mode_repo(tmp_path)
    holder: dict[str, Pipeline] = {}

    def install_then_cancel(directory, bus, *, timeout, reinstall=False):
        holder["pipeline"].cancel()
        return True

    def explode(*_args, **_kwargs):
        raise AssertionError("a cancelled run must not start the build")

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: [
            "frontend/plugin-manager/package-lock.json",
            "frontend/react-neko-chat/src/window.tsx",
        ],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", install_then_cancel)
    monkeypatch.setattr(frontend_mod, "build_frontend", explode)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    config = _config(
        work,
        frontend=FrontendConfig(mode=mode, dev_servers=("plugin-manager",)),
        state_path=state_file,
    )
    pipeline = Pipeline(config, LogBus(), state=LaunchState())
    holder["pipeline"] = pipeline

    result = pipeline.run(dry_run=False)

    assert result.kind == "cancelled"
    saved = LaunchState.load(state_file)
    assert saved.frontend_pending is True
    assert saved.node_deps_pending == {}


# --------------------------------------------------------------------------- #
# dev mode installs build-only projects before the static build (round-12 item 2)
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_installs_plugin_manager_when_it_has_no_dev_server(
    tmp_path: Path, monkeypatch
) -> None:
    """dev_servers without plugin-manager: the build still compiles it, so it is installed."""
    work, state_file = _build_mode_repo(tmp_path)
    chat = work / "frontend" / "react-neko-chat"
    chat.mkdir(parents=True)
    (chat / "package.json").write_text("{}", encoding="utf-8")
    calls: list[tuple] = []

    def fake_install(directory, bus, *, timeout, reinstall=False):
        calls.append(("install", directory.name))
        return True

    def fake_build(config, bus, *, dry_run):
        calls.append(("build",))
        return True

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/package-lock.json"],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", fake_install)
    monkeypatch.setattr(frontend_mod, "build_frontend", fake_build)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("react-neko-chat",)),
        state_path=state_file,
    )

    Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert calls == [("install", "plugin-manager"), ("build",)]
    saved = LaunchState.load(state_file)
    assert saved.node_deps_pending == {}
    assert saved.frontend_pending is False


# --------------------------------------------------------------------------- #
# Waiting for an already-starting instance instead of failing (round-12 item 3)
# --------------------------------------------------------------------------- #


def test_duplicate_event_captures_the_running_owner(tmp_path: Path) -> None:
    import io

    backend = backend_mod.Backend(_config(tmp_path), LogBus())
    payload = {
        "event": "single_instance",
        "payload": {
            "role": "duplicate",
            "owner": {"instance_id": "winner-1", "ports": {"MAIN_SERVER_PORT": 48911}},
        },
    }

    class FakeProcess:
        stdout = io.StringIO("NEKO_EVENT " + json.dumps(payload) + "\n")

    backend.process = FakeProcess()
    backend._pump()

    assert backend.duplicate_owner() == {
        "instance_id": "winner-1",
        "ports": {"MAIN_SERVER_PORT": 48911},
    }


def test_wait_attaches_to_an_existing_instance_that_was_still_starting(
    tmp_path: Path, monkeypatch
) -> None:
    """When our backend exits as a duplicate, wait for the owner instead of failing."""
    class DuplicateBackend:
        ports: dict = {}
        instance_id = ""

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return True

        def duplicate_owner(self) -> dict:
            return {"instance_id": "winner-1"}

        @property
        def exit_code(self) -> int:
            return 0

    owner_ports = {"MAIN_SERVER_PORT": 48911, "MEMORY_SERVER_PORT": 48912, "TOOL_SERVER_PORT": 48913}
    records = iter(
        [
            backend_mod.RuntimeRecord("winner-1", "starting", {}),
            backend_mod.RuntimeRecord("winner-1", "ready", owner_ports),
        ]
    )
    monkeypatch.setattr(backend_mod, "read_runtime_record", lambda path=None, **_kwargs: next(records, None))
    probed_ports: list[dict[str, int]] = []

    def _probe(ports, timeout=1.0):
        probed_ports.append(dict(ports))
        return backend_mod.HealthSnapshot(True, "winner-1", {"MAIN_SERVER_PORT": "main"}, ())

    monkeypatch.setattr(backend_mod, "probe_services", _probe)

    result = backend_mod.wait_until_ready(
        DuplicateBackend(),
        _config(tmp_path, startup=StartupConfig(timeout_seconds=5, slow_seconds=5)),
    )

    assert probed_ports == [owner_ports]
    assert result.ready is True
    assert result.attached is True
    assert result.instance_id == "winner-1"
    assert result.ports == owner_ports


@pytest.mark.usefixtures("official_origin")
def test_pipeline_attaches_to_starting_instance_without_dev_servers(
    tmp_path: Path, monkeypatch
) -> None:
    _seed_, work = _seed(tmp_path)
    starts: list[bool] = []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: starts.append(True) or [])
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(
            ready=True,
            reason="existing",
            instance_id="winner-1",
            ports={"MAIN_SERVER_PORT": 48911},
            attached=True,
        ),
    )

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert result.report.attached is True
    assert result.backend is not None and result.backend.attached is True
    assert starts == []


# --------------------------------------------------------------------------- #
# Owner relaunch after a storage-location migration (round-12 item 1)
# --------------------------------------------------------------------------- #


def test_backend_spawn_sets_owner_relaunch_env(tmp_path: Path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    class FakeProcess:
        stdout = __import__("io").StringIO("")

        def poll(self):
            return 0

    def fake_popen(*_args, **kwargs):
        seen["env"] = kwargs.get("env")
        return FakeProcess()

    monkeypatch.setattr(backend_mod.subprocess, "Popen", fake_popen)
    backend = backend_mod.Backend(_config(tmp_path, launch=LaunchConfig(command=("noop",))), LogBus())

    backend.spawn()
    backend.drain_events()

    assert isinstance(seen["env"], dict)
    assert seen["env"][backend_mod.OWNER_RELAUNCH_ENV] == "1"


def test_storage_migration_restart_event_marks_relaunch_requested(tmp_path: Path) -> None:
    import io

    backend = backend_mod.Backend(_config(tmp_path), LogBus())
    payload = {"event": "storage_migration_restart", "payload": {"relaunch": "owner"}}

    class FakeProcess:
        stdout = io.StringIO("NEKO_EVENT " + json.dumps(payload) + "\n")

    backend.process = FakeProcess()
    backend._pump()

    assert backend.relaunch_requested() is True


def test_run_once_relaunches_backend_after_storage_migration_restart(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.dev_launcher import __main__ as cli
    from scripts.dev_launcher.pipeline import PipelineResult, RunReport

    events: list[str] = []

    class FakeProcess:
        def __init__(self, name: str) -> None:
            self.name = name

        def wait(self) -> int:
            events.append(f"wait:{self.name}")
            return 0

    class FakeBackend:
        def __init__(self, name: str, relaunch: bool) -> None:
            self.process = FakeProcess(name)
            self._relaunch = relaunch
            self.attached = False

        def relaunch_requested(self) -> bool:
            return self._relaunch

    class FakePipeline:
        def __init__(self, config, bus) -> None:
            pass

        def run(self, *, dry_run=False) -> PipelineResult:
            events.append("run")
            return PipelineResult(ok=True, report=RunReport(), backend=FakeBackend("gen1", True))

        def relaunch_backend(self) -> PipelineResult:
            events.append("relaunch")
            return PipelineResult(ok=True, report=RunReport(), backend=FakeBackend("gen2", False))

        def stop_dev_servers(self) -> None:
            events.append("stop_dev_servers")

        def stop_all(self) -> None:
            events.append("stop_all")

    monkeypatch.setattr(cli, "Pipeline", FakePipeline)

    code = cli.run_once(_config(tmp_path), LogBus(), dry_run=False)

    assert code == 0
    assert events == ["run", "wait:gen1", "relaunch", "wait:gen2", "stop_dev_servers"]


def test_duplicate_exit_fails_when_reuse_existing_is_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    """reuse_existing=False must not wait for or attach to another starting instance."""
    class DuplicateBackend:
        ports: dict = {}
        instance_id = ""

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            return backend_mod.HealthSnapshot(False, "", {}, backend_mod.SERVICE_PORTS)

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return True

        def duplicate_owner(self) -> dict:
            return {"instance_id": "winner-1"}

        @property
        def exit_code(self) -> int:
            return 0

    def explode(*_args, **_kwargs):
        raise AssertionError("reuse_existing=False must not probe or wait for another instance")

    monkeypatch.setattr(backend_mod, "read_runtime_record", explode)
    monkeypatch.setattr(backend_mod, "probe_services", explode)

    result = backend_mod.wait_until_ready(
        DuplicateBackend(),
        _config(
            tmp_path,
            startup=StartupConfig(timeout_seconds=5, slow_seconds=5, reuse_existing=False),
        ),
    )

    assert result.ready is False
    assert result.attached is False
    assert "reuse_existing = false" in result.reason


@pytest.mark.usefixtures("official_origin")
def test_storage_migration_restart_during_startup_relaunches_next_generation(
    tmp_path: Path, monkeypatch
) -> None:
    """A clean storage_migration_restart exit before readiness must spawn gen 2."""
    _seed_, work = _seed(tmp_path)
    spawns: list[backend_mod.Backend] = []

    class ExitedCleanly:
        returncode = 0

        def poll(self):
            return 0

    def fake_spawn(self: backend_mod.Backend) -> None:
        spawns.append(self)
        if len(spawns) == 1:
            self._relaunch_requested = True
            self.process = ExitedCleanly()
        else:
            self.ports = {"MAIN_SERVER_PORT": 48911, "MEMORY_SERVER_PORT": 48912, "TOOL_SERVER_PORT": 48913}
            self.instance_id = "gen-2"

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)
    monkeypatch.setattr(
        backend_mod,
        "probe_services",
        lambda ports, timeout=1.0: backend_mod.HealthSnapshot(
            True, "gen-2", {"MAIN_SERVER_PORT": "main"}, ()
        ),
    )

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert len(spawns) == 2
    assert result.backend is spawns[1]
    assert result.report.instance_id == "gen-2"


@pytest.mark.usefixtures("official_origin")
def test_startup_relaunch_loop_is_capped(tmp_path: Path, monkeypatch) -> None:
    """Repeated storage_migration_restart exits during startup must fail instead of looping."""
    _seed_, work = _seed(tmp_path)
    spawns: list[int] = []

    class ExitedCleanly:
        returncode = 0

        def poll(self):
            return 0

    def fake_spawn(self: backend_mod.Backend) -> None:
        spawns.append(1)
        self._relaunch_requested = True
        self.process = ExitedCleanly()

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is False
    assert len(spawns) == 4


# --------------------------------------------------------------------------- #
# Checkout .env NEKO_RUNTIME_STATE_DIR isolates attach lookups (round-13 item 3)
# --------------------------------------------------------------------------- #


def _write_runtime_record(directory: Path, instance_id: str, port: int = 48911) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    record = directory / "launcher.json"
    record.write_text(
        json.dumps(
            {
                "app": "N.E.K.O",
                "instance_id": instance_id,
                "state": "ready",
                "ports": {
                    "MAIN_SERVER_PORT": port,
                    "MEMORY_SERVER_PORT": port + 1,
                    "TOOL_SERVER_PORT": port + 2,
                },
            }
        ),
        encoding="utf-8",
    )
    return record


@pytest.mark.parametrize("path_style", ["forward_slashes", "escaped_native"])
def test_try_attach_respects_isolated_runtime_state_dir_in_repo_dotenv(
    tmp_path: Path, monkeypatch, path_style: str
) -> None:
    """An isolated NEKO_RUNTIME_STATE_DIR in .env must not attach to the default dir's instance."""
    repo = tmp_path / "repo"
    repo.mkdir()
    default_dir = tmp_path / "default_state"
    isolated_dir = tmp_path / "isolated_state"
    isolated_dir.mkdir()
    _write_runtime_record(default_dir, "default-inst")
    # Double-quoted dotenv values parse escapes; raw Windows paths contain sequences
    # such as \\t and \\n. Test the two supported ways to represent the same absolute path.
    value = isolated_dir.as_posix() if path_style == "forward_slashes" else str(isolated_dir).replace("\\", "\\\\")
    (repo / ".env").write_text(f'NEKO_RUNTIME_STATE_DIR="{value}"\n', encoding="utf-8")

    monkeypatch.delenv("NEKO_RUNTIME_STATE_DIR", raising=False)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    assert backend_mod.runtime_record_candidates(repo) == [isolated_dir / "launcher.json"]
    monkeypatch.setattr(backend_mod, "official_record_path", lambda: default_dir / "launcher.json")
    monkeypatch.setattr(backend_mod, "legacy_state_dirs", lambda: [])
    monkeypatch.setattr(
        backend_mod,
        "probe_services",
        lambda ports, timeout=1.0: backend_mod.HealthSnapshot(
            True, "default-inst", {"MAIN_SERVER_PORT": "main"}, ()
        ),
    )

    backend = backend_mod.Backend(_config(repo), LogBus())
    assert backend.try_attach() is None

    # Once the isolated state dir itself has a healthy instance, attach uses that one.
    _write_runtime_record(isolated_dir, "isolated-inst", port=49100)
    monkeypatch.setattr(
        backend_mod,
        "probe_services",
        lambda ports, timeout=1.0: backend_mod.HealthSnapshot(
            True, "isolated-inst", {"MAIN_SERVER_PORT": "main"}, ()
        ),
    )
    snapshot = backend.try_attach()
    assert snapshot is not None
    assert snapshot.instance_id == "isolated-inst"
    assert backend.ports["MAIN_SERVER_PORT"] == 49100


def test_shell_env_wins_over_repo_dotenv_runtime_state_dir(
    tmp_path: Path, monkeypatch
) -> None:
    """Match launcher.py's override=False: caller env beats .env."""
    repo = tmp_path / "repo"
    repo.mkdir()
    shell_dir = tmp_path / "shell_state"
    dotenv_dir = tmp_path / "dotenv_state"
    (repo / ".env").write_text(f"NEKO_RUNTIME_STATE_DIR={dotenv_dir}\n", encoding="utf-8")

    monkeypatch.setenv("NEKO_RUNTIME_STATE_DIR", str(shell_dir))
    candidates = backend_mod.runtime_record_candidates(repo)

    assert candidates == [shell_dir / "launcher.json"]


# --------------------------------------------------------------------------- #
# Self-audit hardening: dead backend after dev-server startup & no double npm ci
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("official_origin")
def test_pipeline_fails_if_backend_exits_while_dev_servers_start(
    tmp_path: Path, monkeypatch
) -> None:
    _seed_, work = _seed(tmp_path)
    stopped: list[str] = []

    class DyingProcess:
        returncode: int | None = None

        def poll(self):
            return self.returncode

    proc = DyingProcess()

    def fake_spawn(self: backend_mod.Backend) -> None:
        self.process = proc

    def fake_start(config, bus, **_kwargs):
        # Backend dies while npm/vite is starting.
        proc.returncode = 9
        return []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="inst", ports={}),
    )
    monkeypatch.setattr(Pipeline, "stop_dev_servers", lambda self: stopped.append("servers"))

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is False
    assert result.failure is not None
    assert result.failure.exit_code == 9
    assert stopped == ["servers"]


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_does_not_reinstall_twice_in_one_run(tmp_path: Path, monkeypatch) -> None:
    """A project already installed before the static build must not be passed as stale to dev servers."""
    work, state_file = _build_mode_repo(tmp_path)
    seen_dev_paths: list[list[str]] = []

    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: [
            "frontend/plugin-manager/package-lock.json",
            "frontend/react-neko-chat/src/window.tsx",
        ],
    )
    monkeypatch.setattr(frontend_mod, "ensure_node_dependencies", lambda *a, **k: True)
    monkeypatch.setattr(frontend_mod, "build_frontend", lambda *a, **k: True)
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod,
        "start_dev_servers",
        lambda config, bus, *, changed_paths=(), **_kwargs: seen_dev_paths.append(list(changed_paths)) or [],
    )
    _ready_backend_stubs(monkeypatch)
    config = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        launch=LaunchConfig(enabled=True, command=("noop",)),
        state_path=state_file,
    )

    result = Pipeline(config, LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert seen_dev_paths == [["frontend/react-neko-chat/src/window.tsx"]]


@pytest.mark.usefixtures("official_origin")
def test_pipeline_hands_storage_migration_exit_during_dev_server_start_to_relaunch(
    tmp_path: Path, monkeypatch
) -> None:
    """A clean storage_migration_restart exit while dev servers start is not a failure."""
    _seed_, work = _seed(tmp_path)

    class MigratingProcess:
        returncode: int | None = None

        def poll(self):
            return self.returncode

    proc = MigratingProcess()
    holder: dict[str, backend_mod.Backend] = {}

    def fake_spawn(self: backend_mod.Backend) -> None:
        self.process = proc
        holder["backend"] = self

    def fake_start(config, bus, **_kwargs):
        holder["backend"]._relaunch_requested = True
        proc.returncode = 0
        return []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", fake_start)
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="inst", ports={}),
    )

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert result.backend is not None
    assert result.backend.relaunch_requested() is True


# --------------------------------------------------------------------------- #
# Takeover follow-ups: dotenv rules, interrupt recovery, mode switches, pump
# --------------------------------------------------------------------------- #


def test_dotenv_quoted_value_stops_at_the_closing_quote(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        'NEKO_RUNTIME_STATE_DIR="./state" # isolated\n'
        "OTHER='value with spaces'\n"
        "UNQUOTED=value # trailing\n",
        encoding="utf-8",
    )

    values = backend_mod._read_dotenv(env)

    assert values["NEKO_RUNTIME_STATE_DIR"] == "./state"
    assert values["OTHER"] == "value with spaces"
    assert values["UNQUOTED"] == "value"


def test_runtime_record_uses_the_backend_state_directory_rules(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(backend_mod, "official_record_path", lambda: tmp_path / "official.json")
    monkeypatch.setattr(backend_mod, "legacy_state_dirs", lambda: (tmp_path / "legacy",))

    # No override anywhere: the official record plus legacy locations.
    monkeypatch.delenv(backend_mod.RUNTIME_STATE_DIR_ENV, raising=False)
    assert backend_mod.runtime_record_candidates(repo) == [
        tmp_path / "official.json",
        tmp_path / "legacy" / "launcher.json",
    ]

    # .env wins, and a relative value is rebased on the checkout the backend runs in.
    (repo / ".env").write_text('NEKO_RUNTIME_STATE_DIR="./from-env-file"\n', encoding="utf-8")
    assert backend_mod.runtime_record_candidates(repo) == [
        repo / "from-env-file" / "launcher.json"
    ]

    # An empty inherited key still wins over .env, exactly like launcher.py.
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, "")
    assert backend_mod.runtime_record_candidates(repo) == [
        tmp_path / "official.json",
        tmp_path / "legacy" / "launcher.json",
    ]

    # A relative inherited value is resolved against the target checkout, not the
    # launcher's own working directory.
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, ".runtime")
    assert backend_mod.runtime_record_candidates(repo) == [repo / ".runtime" / "launcher.json"]

    # `~` is literal for the backend, so it must stay literal here too.
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, "~/state")
    assert backend_mod.runtime_record_candidates(repo) == [repo / "~" / "state" / "launcher.json"]


@pytest.mark.usefixtures("official_origin")
def test_an_interrupted_update_still_owes_the_pull_on_the_next_run(
    tmp_path: Path, monkeypatch
) -> None:
    seed, work = _seed(tmp_path)
    base = gitops.current_head(work)
    (seed / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    # Simulate the previous run being interrupted after the fast-forward but before
    # the plan was recorded: the checkout is already at v2, the base still points v1.
    _git(work, "pull", "--ff-only", "origin", "main")
    synced: list[bool] = []
    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod, "sync_dependencies", lambda config, bus, *, dry_run: synced.append(True) or True
    )

    state = LaunchState(pending_update_base=base)
    result = Pipeline(_config(work), LogBus(), state=state).run(dry_run=False)

    assert result.ok is True
    assert synced == [True]
    assert state.deps_pending is False
    assert state.pending_update_base == ""


@pytest.mark.usefixtures("official_origin")
def test_a_dev_mode_change_still_forces_a_build_after_switching_to_build_mode(
    tmp_path: Path, monkeypatch
) -> None:
    work, state_file = _build_mode_repo(tmp_path)
    builds: list[bool] = []

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod, "build_frontend", lambda config, bus, *, dry_run: builds.append(True) or True
    )
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [])
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="x", ports={"MAIN_SERVER_PORT": 1}),
    )
    monkeypatch.setattr(
        gitops,
        "changed_paths",
        lambda repo, before, after: ["frontend/plugin-manager/src/app.ts"],
    )

    state = LaunchState()
    dev = _config(
        work,
        frontend=FrontendConfig(mode="dev", dev_servers=("plugin-manager",)),
        state_path=state_file,
    )
    Pipeline(dev, LogBus(), state=state).run(dry_run=False)
    assert builds == []
    assert state.static_build_stale is True

    # The checkout now has no diff, but the packaged output is still the old one.
    monkeypatch.setattr(gitops, "changed_paths", lambda repo, before, after: [])
    build = _config(work, state_path=state_file)
    Pipeline(build, LogBus(), state=LaunchState.load(state_file)).run(dry_run=False)

    assert builds == [True]
    assert LaunchState.load(state_file).static_build_stale is False


@pytest.mark.usefixtures("official_origin")
def test_backend_dying_after_the_dev_servers_start_is_a_failure(
    tmp_path: Path, monkeypatch
) -> None:
    _seed_, work = _seed(tmp_path)
    stopped: list[bool] = []

    class FakeProcess:
        pid = 1
        returncode = 1

        def poll(self):
            return 1

    server = frontend_mod.DevServer(
        "plugin-manager", 5173, FakeProcess(), __import__("collections").deque()
    )

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend_mod, "start_dev_servers", lambda *a, **k: [server])
    monkeypatch.setattr(frontend_mod, "stop_dev_servers", lambda servers, bus: stopped.append(True))
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "exited", lambda self: True)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *a, **k: backend_mod.ReadyResult(ready=True, instance_id="inst", ports={}),
    )

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is False
    assert result.failure is not None
    assert "提前退出" in (result.failure.detail or result.failure.reason)
    assert stopped == [True]


def test_drain_events_reports_an_incomplete_read() -> None:
    backend = backend_mod.Backend(_config(Path(".")), LogBus())
    blocker = threading.Event()
    reader = threading.Thread(target=blocker.wait, daemon=True)
    backend._reader = reader
    reader.start()
    try:
        assert backend.drain_events(timeout=0.01) is False
    finally:
        blocker.set()
        reader.join(timeout=1)


def test_a_blocked_log_sink_does_not_delay_control_events(monkeypatch) -> None:
    backend = backend_mod.Backend(_config(Path(".")), LogBus())
    entered = threading.Event()
    release = threading.Event()
    written: list[str] = []

    def slow_write(line: str) -> None:
        written.append(line)
        entered.set()
        release.wait()

    monkeypatch.setattr(backend.bus, "write", slow_write)

    class FakeStdout:
        def __init__(self) -> None:
            self.lines = iter(
                [
                    "plain log\n",
                    'NEKO_EVENT {"event": "storage_migration_restart", "payload": {}}\n',
                    "",
                ]
            )

        def readline(self) -> str:
            return next(self.lines, "")

    class FakeProcess:
        stdout = FakeStdout()

    backend.process = FakeProcess()
    backend._ensure_log_pipeline()
    reader = threading.Thread(target=backend._pump, daemon=True)
    reader.start()
    try:
        assert entered.wait(timeout=2)
        reader.join(timeout=2)
        assert not reader.is_alive()
        assert backend.relaunch_requested() is True
        assert written == ["plain log"]
    finally:
        release.set()
        reader.join(timeout=1)
        assert backend._writer is not None
        backend._writer.join(timeout=1)
        assert not reader.is_alive() and not backend._writer.is_alive()


# --------------------------------------------------------------------------- #
# attach_existing handoff is a reuse, not an early exit (#4568 round-3)
# --------------------------------------------------------------------------- #


_EXISTING_PORTS = {"MAIN_SERVER_PORT": 48911, "MEMORY_SERVER_PORT": 48912, "TOOL_SERVER_PORT": 48913}


def _attach_handoff_backend(
    tmp_path: Path, *, reuse_existing: bool = True, with_attach_event: bool = True
) -> backend_mod.Backend:
    """A backend whose output is the real attach path: port_plan, attach_existing, exit 0."""
    import io

    lines = [
        {
            "event": "port_plan",
            "payload": {
                "instance_id": "existing-1",
                "launcher_instance_id": "spawned-1",
                "selected": _EXISTING_PORTS,
                "internal_selected": {},
            },
        }
    ]
    if with_attach_event:
        lines.append(
            {
                "event": "attach_existing",
                "payload": {
                    "instance_id": "existing-1",
                    "launcher_instance_id": "spawned-1",
                    "selected": _EXISTING_PORTS,
                },
            }
        )

    class ExitedProcess:
        returncode = 0
        stdout = io.StringIO("".join("NEKO_EVENT " + json.dumps(line) + "\n" for line in lines))

        def poll(self):
            return 0

    config = _config(
        tmp_path,
        startup=StartupConfig(timeout_seconds=5, slow_seconds=5, reuse_existing=reuse_existing),
    )
    backend = backend_mod.Backend(config, LogBus())
    backend.process = ExitedProcess()
    backend._pump()
    return backend


def _healthy_existing(monkeypatch) -> list[dict]:
    probed: list[dict] = []

    def probe(ports, timeout=1.0):
        probed.append(dict(ports))
        return backend_mod.HealthSnapshot(True, "existing-1", {"MAIN_SERVER_PORT": "main"}, ())

    monkeypatch.setattr(backend_mod, "probe_services", probe)
    return probed


def test_attach_existing_handoff_is_reported_as_reuse(tmp_path: Path, monkeypatch) -> None:
    backend = _attach_handoff_backend(tmp_path)
    _healthy_existing(monkeypatch)

    assert backend.attach_existing() is True
    result = backend_mod.wait_until_ready(backend, backend.config)

    assert result.ready is True
    assert result.attached is True
    assert result.instance_id == "existing-1"
    assert result.ports == _EXISTING_PORTS


def test_port_plan_alone_already_marks_the_handoff(tmp_path: Path, monkeypatch) -> None:
    """A probe landing between port_plan and attach_existing must not claim ownership."""
    backend = _attach_handoff_backend(tmp_path, with_attach_event=False)
    _healthy_existing(monkeypatch)

    result = backend_mod.wait_until_ready(backend, backend.config)

    assert result.ready is True
    assert result.attached is True


def test_attach_existing_handoff_respects_reuse_existing_false(
    tmp_path: Path, monkeypatch
) -> None:
    backend = _attach_handoff_backend(tmp_path, reuse_existing=False)
    _healthy_existing(monkeypatch)

    result = backend_mod.wait_until_ready(backend, backend.config)

    assert result.ready is False
    assert result.attached is False
    assert "reuse_existing = false" in result.reason


def test_attach_existing_handoff_waits_for_the_instance_after_a_clean_exit(
    tmp_path: Path, monkeypatch
) -> None:
    """Exit seen before the first healthy probe: wait for the instance, do not fail."""
    backend = _attach_handoff_backend(tmp_path)
    calls: list[int] = []

    def probe(ports, timeout=1.0):
        calls.append(1)
        ready = len(calls) > 1
        return backend_mod.HealthSnapshot(
            ready, "existing-1" if ready else "", {"MAIN_SERVER_PORT": "main"} if ready else {}, ()
        )

    monkeypatch.setattr(backend_mod, "probe_services", probe)
    monkeypatch.setattr(backend_mod, "read_runtime_record", lambda path=None, **_kwargs: None)

    result = backend_mod.wait_until_ready(backend, backend.config)

    assert result.ready is True
    assert result.attached is True
    assert result.ports == _EXISTING_PORTS


def test_normal_port_plan_is_not_a_handoff(tmp_path: Path) -> None:
    import io

    payload = {
        "event": "port_plan",
        "payload": {"instance_id": "own-1", "selected": _EXISTING_PORTS, "internal_selected": {}},
    }

    class FakeProcess:
        stdout = io.StringIO("NEKO_EVENT " + json.dumps(payload) + "\n")

    backend = backend_mod.Backend(_config(tmp_path), LogBus())
    backend.process = FakeProcess()
    backend._pump()

    assert backend.attach_existing() is False


@pytest.mark.usefixtures("official_origin")
def test_dev_mode_attach_handoff_succeeds_without_an_early_exit_failure(
    tmp_path: Path, monkeypatch
) -> None:
    """dev mode: the handoff goes down the reuse branch instead of failing after vite starts."""
    _seed_, work = _seed(tmp_path)
    starts: list[bool] = []
    handoff = _attach_handoff_backend(tmp_path / "handoff")

    def fake_spawn(self: backend_mod.Backend) -> None:
        self.process = handoff.process
        self.instance_id = handoff.instance_id
        self.ports = dict(handoff.ports)
        self._attach_existing = True

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(
        frontend_mod, "start_dev_servers", lambda *a, **k: starts.append(True) or []
    )
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.Backend, "spawn", fake_spawn)
    _healthy_existing(monkeypatch)

    result = Pipeline(_dev_config(work), LogBus(), state=LaunchState()).run(dry_run=False)

    assert result.ok is True
    assert result.report.attached is True
    assert result.backend is not None and result.backend.attached is True
    assert starts == []


# --------------------------------------------------------------------------- #
# dev mode points at the plugin mutation opt-in, never sets it (#4568 round-3)
# --------------------------------------------------------------------------- #


def _dev_reminder_lines(tmp_path: Path, monkeypatch, *, dotenv: str | None = None) -> list[str]:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "commit", "--allow-empty", "-m", "initial")
    if dotenv is not None:
        (work / ".env").write_text(dotenv, encoding="utf-8")

    key = "NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS"
    parent_value = os.environ.get(key)
    child_values: list[dict[str, str]] = []
    real_popen = subprocess.Popen

    def fake_popen(command, *args, **kwargs):
        if command != ["noop"]:
            return real_popen(command, *args, **kwargs)
        env = kwargs["env"]
        child_values.append({key: env[key]} if key in env else {})
        return SimpleNamespace(stdout=StringIO(), poll=lambda: None)

    monkeypatch.setattr(frontend_mod, "frontend_outputs_missing", lambda repo: False)
    # With the first project skipped, the plugin-manager gets the first actual port.
    monkeypatch.setattr(
        frontend_mod,
        "start_dev_servers",
        lambda *args, **kwargs: [SimpleNamespace(name="plugin-manager", port=5180)],
    )
    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: None)
    monkeypatch.setattr(backend_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        backend_mod,
        "wait_until_ready",
        lambda *args, **kwargs: backend_mod.ReadyResult(ready=True, instance_id="test"),
    )
    bus = LogBus()
    config = _config(
        work,
        update=UpdateConfig(enabled=False),
        frontend=FrontendConfig(mode="dev", dev_servers=("missing", "plugin-manager"), dev_port=5180),
        launch=LaunchConfig(enabled=True, command=("noop",)),
    )
    pipeline = Pipeline(config, bus, state=LaunchState())
    try:
        result = pipeline.run(dry_run=False)
    finally:
        if pipeline.backend is not None:
            assert pipeline.backend.drain_events(timeout=2)
            if pipeline.backend._writer is not None:
                pipeline.backend._writer.join(timeout=2)
                assert not pipeline.backend._writer.is_alive()

    assert result.ok
    # Assert on the environment sent by the real Backend.spawn(), not a later lookup.
    # A checkout .env is read by the source launcher, not injected into Popen here.
    assert child_values == ([{key: parent_value}] if parent_value is not None else [{}])
    assert os.environ.get(key) == parent_value
    return [line for line in bus.tail(200) if key in line]


def test_dev_mode_reminds_about_plugin_mutation_origins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS", raising=False)

    lines = _dev_reminder_lines(tmp_path, monkeypatch)

    assert len(lines) == 1
    assert "NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS=http://localhost:5180" in lines[0]


@pytest.mark.parametrize("origins", ["http://localhost:5180", " http://localhost:5173, HTTP://127.0.0.1:5180/ "])
def test_dev_mode_reminder_is_silent_when_the_origin_is_configured(
    tmp_path: Path, monkeypatch, origins: str
) -> None:
    monkeypatch.setenv("NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS", origins)

    assert _dev_reminder_lines(tmp_path, monkeypatch) == []


@pytest.mark.parametrize("from_dotenv", [False, True])
def test_dev_mode_reminder_is_shown_if_only_the_old_port_is_allowed(
    tmp_path: Path, monkeypatch, from_dotenv: bool
) -> None:
    key = "NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS"
    old_origin = "http://localhost:5173"
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    if from_dotenv:
        monkeypatch.delenv(key, raising=False)
        lines = _dev_reminder_lines(tmp_path, monkeypatch, dotenv=f"{key}={old_origin}\n")
    else:
        monkeypatch.setenv(key, old_origin)
        lines = _dev_reminder_lines(tmp_path, monkeypatch)

    assert len(lines) == 1
    assert f"{key}=http://localhost:5180" in lines[0]


def test_dev_mode_reminder_reads_the_checkout_dotenv(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)

    lines = _dev_reminder_lines(
        tmp_path,
        monkeypatch,
        dotenv="NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS=http://localhost:5180\n",
    )

    assert lines == []


# ---------------------------------------------------------------------------
# Merged from test_launcher_fallback_ports.py
# ---------------------------------------------------------------------------

# Fallback port picking must skip every N.E.K.O default port, retired ones included.



def test_fallback_skips_known_and_retired_default_ports(monkeypatch):
    from launcher_core import runtime as launcher

    monkeypatch.setattr(launcher, "_is_port_bindable", lambda port: True)

    assert launcher._pick_fallback_port(48910, set()) == 48919
    assert launcher._pick_fallback_port(48916, set()) == 48919


# ---------------------------------------------------------------------------
# Merged from test_launcher_project_env_static.py
# ---------------------------------------------------------------------------

# The source launcher must apply project-local development overrides first.
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.


from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_launcher_loads_project_env_before_runtime_imports() -> None:
    source = (ROOT / "launcher.py").read_text(encoding="utf-8")
    load = source.index('_load_dotenv(_Path(__file__).resolve().with_name(".env"), override=False)')
    bootstrap = source.index("_ensure_utf8_filesystem_encoding()")
    runtime = source.index("from launcher_core.runtime import start_launcher")
    assert load < bootstrap < runtime
