"""Backend readiness, ownership and log-pressure regressions for the developer launcher."""

from __future__ import annotations

import io
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev_launcher import backend as backend_mod
from scripts.dev_launcher.config import LauncherConfig, RepoConfig, StartupConfig
from scripts.dev_launcher.logbus import LogBus

_PORTS = {"MAIN_SERVER_PORT": 48911, "MEMORY_SERVER_PORT": 48912, "TOOL_SERVER_PORT": 48913}
_ROLES = {48911: "main", 48912: "memory", 48913: "agent"}


def _state_record(directory: Path, instance_id: str, ports: dict[str, int]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "launcher.json").write_text(
        json.dumps({"app": "N.E.K.O", "state": "ready", "instance_id": instance_id, "ports": ports}),
        encoding="utf-8",
    )


def _event_line(name: str, **payload) -> str:
    return "NEKO_EVENT " + json.dumps({"event": name, "payload": payload}) + "\n"


@pytest.mark.parametrize("first_probe_ready", [True, False])
@pytest.mark.parametrize("record", ["absent", "different-id", "different-ports", "matching"])
def test_isolated_port_handoff_requires_matching_runtime_record(
    tmp_path: Path, monkeypatch, record: str, first_probe_ready: bool
) -> None:
    isolated = tmp_path / "isolated"
    default = tmp_path / "default"
    _state_record(default, "existing", _PORTS)
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, "./isolated")
    monkeypatch.setattr(backend_mod, "official_record_path", lambda: default / "launcher.json")
    if record == "different-id":
        _state_record(isolated, "other", _PORTS)
    elif record == "different-ports":
        _state_record(isolated, "existing", {**_PORTS, "MAIN_SERVER_PORT": 49011})
    elif record == "matching":
        _state_record(isolated, "existing", _PORTS)

    config = LauncherConfig(repo=RepoConfig(path=tmp_path))
    backend = backend_mod.Backend(config, LogBus())
    backend.process = SimpleNamespace(
        poll=lambda: 0,
        returncode=0,
        stdout=io.StringIO(_event_line("attach_existing", instance_id="existing", selected=_PORTS)),
    )
    backend._pump()
    assert backend._writer is not None
    backend._writer.join(timeout=3)
    assert not backend._writer.is_alive()
    good = backend_mod.HealthSnapshot(True, "existing", {}, ())
    not_ready = backend_mod.HealthSnapshot(False, "", {}, tuple(_PORTS))
    snapshots = iter([good] if first_probe_ready else [not_ready, good])
    monkeypatch.setattr(backend_mod, "probe_services", lambda *args, **kwargs: next(snapshots))

    result = backend_mod.wait_until_ready(backend, config)

    assert result.attached == result.ready == (record == "matching")
    if record != "matching":
        assert "未跨目录复用" in result.reason


def test_isolated_duplicate_does_not_probe_unverified_event_ports(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, "./isolated")
    config = LauncherConfig(
        repo=RepoConfig(path=tmp_path), startup=StartupConfig(timeout_seconds=0, slow_seconds=0)
    )
    backend = backend_mod.Backend(config, LogBus())
    backend.process = SimpleNamespace(poll=lambda: 0, returncode=0)
    backend._duplicate_owner = {"instance_id": "existing", "ports": _PORTS}
    monkeypatch.setattr(backend_mod, "probe_services", lambda *a, **k: pytest.fail("unverified ports probed"))

    result = backend_mod.wait_until_ready(backend, config)

    assert not result.ready and not result.attached


def test_isolated_pre_attach_rejects_record_without_instance_identity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(backend_mod.RUNTIME_STATE_DIR_ENV, "./isolated")
    _state_record(tmp_path / "isolated", "", _PORTS)
    monkeypatch.setattr(backend_mod, "probe_services", lambda *a, **k: pytest.fail("unverified ports probed"))
    backend = backend_mod.Backend(LauncherConfig(repo=RepoConfig(path=tmp_path)), LogBus())

    assert backend.try_attach() is None
    assert not backend.attached


@pytest.mark.parametrize("ports,missing,expected_calls", [
    (_PORTS, (), [48911, 48912, 48913]),
    ({**_PORTS, "MAIN_SERVER_PORT": 48912, "MEMORY_SERVER_PORT": 48911},
     ("MAIN_SERVER_PORT", "MEMORY_SERVER_PORT"), [48912, 48911, 48913]),
    (dict.fromkeys(_PORTS, 48911), ("MEMORY_SERVER_PORT", "TOOL_SERVER_PORT"), [48911]),
])
def test_health_requires_distinct_ports_and_the_expected_roles(
    monkeypatch, ports: dict[str, int], missing: tuple[str, ...], expected_calls: list[int]
) -> None:
    probed = []

    def health(port, *, timeout):
        probed.append(port)
        return {"app": "N.E.K.O", "status": "ok", "instance_id": "same", "service": _ROLES[port]}

    monkeypatch.setattr(backend_mod, "http_health", health)
    snapshot = backend_mod.probe_services(ports)

    assert snapshot.ready == (not missing)
    assert snapshot.missing == missing
    assert probed == expected_calls


@pytest.mark.parametrize("override,expected", [(None, "from-file"), ("from-shell", "from-shell")])
def test_runtime_directory_dotenv_uses_launcher_interpolation(
    tmp_path: Path, monkeypatch, override: str | None, expected: str
) -> None:
    monkeypatch.delenv(backend_mod.RUNTIME_STATE_DIR_ENV, raising=False)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    if override is None:
        monkeypatch.delenv("NEKO_TEST_RUNTIME_PARENT", raising=False)
    else:
        monkeypatch.setenv("NEKO_TEST_RUNTIME_PARENT", override)
    (tmp_path / ".env").write_text(
        'NEKO_TEST_RUNTIME_PARENT=from-file\nNEKO_RUNTIME_STATE_DIR="${NEKO_TEST_RUNTIME_PARENT}/nested" # note\n',
        encoding="utf-8",
    )

    assert backend_mod.runtime_record_candidates(tmp_path) == [tmp_path / expected / "nested" / "launcher.json"]
    assert backend_mod.RUNTIME_STATE_DIR_ENV not in os.environ
    assert os.environ.get("NEKO_TEST_RUNTIME_PARENT") == override


def test_slow_sink_keeps_backend_events_bounded_and_does_not_block_eof(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(backend_mod, "_LOG_BACKLOG", 4)
    monkeypatch.setattr(backend_mod, "_EVENT_HISTORY", 3)
    backend = backend_mod.Backend(LauncherConfig(repo=RepoConfig(path=tmp_path)), LogBus())
    sink_entered = threading.Event()
    release_sink = threading.Event()
    written: list[str] = []

    def write(line: str) -> None:
        written.append(line)
        if line == "first":
            sink_entered.set()
            release_sink.wait(timeout=5)

    monkeypatch.setattr(backend.bus, "write", write)
    later_lines = [_event_line("startup_ready"), *(_event_line("progress", n=i) for i in range(12)),
                   _event_line("storage_migration_restart")]

    class ControlledStdout(io.StringIO):
        def readline(self, *args):
            if self.tell() == len("first\n"):
                assert sink_entered.wait(timeout=3), "writer did not receive first line"
            return super().readline(*args)

    backend.process = SimpleNamespace(stdout=ControlledStdout("first\n" + "".join(later_lines)))
    backend._reader = threading.Thread(target=backend._pump, daemon=True)
    backend._reader.start()
    try:
        assert backend.drain_events(timeout=3)
        assert written == ["first"]  # The reader reached EOF while the sink was still blocked.
        assert backend.saw_ready_event()
        assert backend.relaunch_requested()
        assert [event.name for event in backend.events] == ["progress", "progress", "storage_migration_restart"]
    finally:
        release_sink.set()
        backend._reader.join(timeout=3)
        assert backend._writer is not None
        backend._writer.join(timeout=3)
        assert not backend._reader.is_alive()
        assert not backend._writer.is_alive()
    assert "10 行" in written[1]
    assert written[2:] == [line.rstrip("\n") for line in later_lines[-4:]]
