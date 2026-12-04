"""Developer-mode launcher backend: configuration, git update, and readiness.

The launcher is a package under ``scripts/``; these tests exercise it without a
display, without network access, and without touching the real checkout.
"""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from scripts.dev_launcher import backend as backend_mod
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
from scripts.dev_launcher.errors import build_failure, diagnostics_report
from scripts.dev_launcher.logbus import LogBus
from scripts.dev_launcher.pipeline import Pipeline


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


def test_example_config_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "dev_launcher.toml"
    path.write_text(example_toml(), encoding="utf-8")

    config = load_config(path)

    assert config.repo.branch == "main"
    assert config.update.on_dirty == "skip"
    assert config.frontend.mode == "build"
    assert config.fastgithub.enabled is False
    assert config.launch.command == ("uv", "run", "python", "launcher.py")
    assert "[ui]" not in example_toml()


def test_missing_repo_path_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("[update]\nenabled = true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="repo.path"):
        load_config(path)


@pytest.mark.parametrize("value", ["merge", "reset", ""])
def test_unknown_dirty_policy_is_rejected(tmp_path: Path, value: str) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(f'[repo]\npath = "x"\n[update]\non_dirty = "{value}"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="on_dirty"):
        load_config(path)


def test_unknown_frontend_mode_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text('[repo]\npath = "x"\n[frontend]\nmode = "watch"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="frontend.mode"):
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


def test_update_pulls_new_commits(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.updated is True
    assert gitops.current_head(work) == gitops.current_head(seed)


def test_dirty_worktree_is_left_alone_by_default(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    before = gitops.current_head(work)
    (work / "README.md").write_text("local\n", encoding="utf-8")

    outcome = gitops.update_checkout(_config(work), LogBus(), dry_run=False)

    assert outcome.attempted is False
    assert gitops.current_head(work) == before
    assert (work / "README.md").read_text(encoding="utf-8") == "local\n"


def test_stash_policy_restores_local_work(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "other.txt").write_text("remote\n", encoding="utf-8")
    _commit_all(seed, "other")
    _git(seed, "push", "origin", "main")
    (work / "local.txt").write_text("mine\n", encoding="utf-8")

    config = _config(work, update=UpdateConfig(on_dirty="stash"))
    outcome = gitops.update_checkout(config, LogBus(), dry_run=False)

    assert outcome.updated is True
    assert (work / "local.txt").read_text(encoding="utf-8") == "mine\n"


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
    assert routes[-1].extra_config == ()


@pytest.mark.parametrize(
    ("proxy", "expected"),
    [
        ("http://127.0.0.1:38457", ("127.0.0.1", 38457)),
        ("127.0.0.1:9050", ("127.0.0.1", 9050)),
        ("https://proxy.example", ("proxy.example", 443)),
        ("not a url", None),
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


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #


def test_pipeline_reports_a_non_repository(tmp_path: Path) -> None:
    result = Pipeline(_config(tmp_path), LogBus()).run(dry_run=True)

    assert result.ok is False
    assert result.failure is not None


def test_pipeline_dry_run_changes_nothing(tmp_path: Path) -> None:
    seed, work = _seed(tmp_path)
    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _commit_all(seed, "v2")
    _git(seed, "push", "origin", "main")
    before = gitops.current_head(work)

    result = Pipeline(_config(work), LogBus()).run(dry_run=True)

    assert result.ok is True
    assert result.report.updated is False
    assert gitops.current_head(work) == before


def test_pipeline_hands_a_callable_stop_hook_to_the_wait_loop(tmp_path: Path, monkeypatch) -> None:
    """Regression: passing ``self.cancelled`` (a bool) broke the first real launch."""
    _seed_, work = _seed(tmp_path)
    seen: dict[str, object] = {}

    def fake_wait(backend, config, *, on_progress=None, should_stop=None):
        seen["callable"] = callable(should_stop)
        assert should_stop() is False
        return backend_mod.ReadyResult(ready=True, instance_id="inst-x", ports={"MAIN_SERVER_PORT": 1})

    monkeypatch.setattr(backend_mod.Backend, "try_attach", lambda self: False)
    monkeypatch.setattr(backend_mod.Backend, "spawn", lambda self: None)
    monkeypatch.setattr(backend_mod, "wait_until_ready", fake_wait)

    config = _config(work, launch=LaunchConfig(enabled=True, command=("noop",)))
    result = Pipeline(config, LogBus()).run(dry_run=False)

    assert seen["callable"] is True
    assert result.ok is True
    assert result.report.ready is True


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


def test_wait_accepts_the_health_signal(tmp_path: Path) -> None:
    class Healthy:
        ports = {"MAIN_SERVER_PORT": 1, "MEMORY_SERVER_PORT": 2, "TOOL_SERVER_PORT": 3}
        instance_id = ""

        def saw_ready_event(self) -> bool:
            return False

        def healthy(self):
            return backend_mod.HealthSnapshot(True, "inst-9", {"MAIN_SERVER_PORT": "main"}, ())

        def saw_failure_event(self) -> bool:
            return False

        def exited(self) -> bool:
            return False

        @property
        def exit_code(self):
            return None

    result = backend_mod.wait_until_ready(Healthy(), _config(tmp_path))

    assert result.ready is True
    assert result.instance_id == "inst-9"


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
    from scripts.dev_launcher.errors import classify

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
