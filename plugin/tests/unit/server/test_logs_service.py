"""Contracts for the single file-backed log application (no private watchers)."""
from __future__ import annotations

import io
import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from plugin.server.application.logs import LogService
from plugin.server.application.logs import service as service_module
from plugin.server.domain.errors import ServerDomainError
from plugin.logging_layout import sanitize_log_identifier

pytestmark = pytest.mark.plugin_unit


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(service_module, "resolve_plugin_log_directory", lambda **_: tmp_path)
    return LogService()


def write_log(tmp_path, message="regular", plugin_id="demo", suffix="20261026.log"):
    path = tmp_path / f"N.E.K.O_Plugin_{sanitize_log_identifier(plugin_id)}_{suffix}"
    path.write_text(f"2026-10-26 12:00:00 - INFO - {message}\n", encoding="utf-8")
    return path


def messages(packet):
    return [entry["message"] for entry in packet.logs]


def test_read_does_not_create_directory(monkeypatch, tmp_path):
    missing = tmp_path / "missing" / "plugin"
    monkeypatch.setattr(service_module, "resolve_plugin_log_directory", lambda **_: missing)
    service = LogService()
    assert service.get_plugin_logs(plugin_id="demo").logs == []
    assert service.get_plugin_log_files("demo") == []
    assert service.files_for_export("demo") == []
    assert service.get_plugin_log_directory("demo") == missing
    assert not missing.exists()


@pytest.mark.parametrize("plugin_id", ["../demo", "demo/foo", "demo\\foo", "foo\n", "foo\r", ""])
def test_all_operations_validate_target(service, plugin_id):
    for operation in [lambda: service.get_plugin_logs(plugin_id=plugin_id),
                      lambda: service.get_plugin_log_directory(plugin_id),
                      lambda: service.get_plugin_log_files(plugin_id),
                      lambda: service.files_for_export(plugin_id),
                      lambda: service.open_session(plugin_id)]:
        with pytest.raises(ServerDomainError) as error:
            operation()
        assert error.value.status_code == 400


def test_query_and_export_share_exact_ownership(service, tmp_path):
    daily = write_log(tmp_path, "mine", plugin_id="foo")
    write_log(tmp_path, "other", plugin_id="foo_bar")
    error = write_log(tmp_path, "error", plugin_id="foo", suffix="error.log.2")
    rotation = write_log(tmp_path, "past", plugin_id="foo", suffix="20261025.log.2026-10-25")
    write_log(tmp_path, "invalid", plugin_id="foo", suffix="20261026.log.tmp")
    assert messages(service.get_plugin_logs(plugin_id="foo")) == ["mine"]
    assert set(service.files_for_export("foo")) == {daily, error, rotation}
    assert {entry["filename"] for entry in service.get_plugin_log_files("foo")} == {
        daily.name, error.name, rotation.name}


def test_long_id_is_identical_for_read_and_export(service, tmp_path):
    plugin_id = "a" * 70
    path = write_log(tmp_path, plugin_id=plugin_id)
    assert service.files_for_export(plugin_id) == [path]
    assert messages(service.get_plugin_logs(plugin_id=plugin_id)) == ["regular"]


def test_tail_excludes_newer_error_and_supports_rotation_only(service, tmp_path):
    daily = write_log(tmp_path)
    write_log(tmp_path, "error", suffix="error.log")
    os.utime(daily, (1, 1))
    assert messages(service.get_plugin_logs(plugin_id="demo")) == ["regular"]
    daily.rename(daily.with_suffix(".log.1"))
    assert messages(service.get_plugin_logs(plugin_id="demo")) == ["regular"]


def test_server_legacy_is_labelled_and_never_assigned_to_plugin(service, tmp_path):
    legacy = tmp_path / "N.E.K.O_Plugin_20261026.log"
    legacy.write_text("shared history\n", encoding="utf-8")
    result = service.get_plugin_logs(plugin_id="_server")
    assert result.legacy_source is True
    assert messages(result) == ["shared history"]
    assert service.get_plugin_logs(plugin_id="demo").logs == []
    canonical = tmp_path / "N.E.K.O_PluginServer_20261026.log"
    canonical.write_text("server\n", encoding="utf-8")
    os.utime(canonical, (1, 1))
    result = service.get_plugin_logs(plugin_id="_server")
    assert result.legacy_source is False
    assert messages(result) == ["server"]
    assert set(service.files_for_export("_server")) == {canonical, legacy}


def test_snapshot_follow_and_second_subscriber_have_independent_progress(service, tmp_path):
    path = write_log(tmp_path, "first")
    first = service.open_session("demo", lines=500)
    initial = first.snapshot()
    with path.open("a") as stream:
        stream.write("second\n")
    second = service.open_session("demo", lines=500)
    assert messages(second.snapshot()) == ["first", "second"]
    appended = first.poll()
    assert messages(appended) == ["second"]
    assert initial.logs[0]["id"] != appended.logs[0]["id"]
    assert first.poll() is None
    assert second.poll() is None


def test_snapshot_and_increment_share_same_query(service, tmp_path):
    path = write_log(tmp_path, "hello")
    session = service.open_session("demo", lines=500, level="INFO", search="hello")
    assert messages(session.snapshot()) == ["hello"]
    with path.open("a") as stream:
        stream.write("2026-10-26 12:00:01 - ERROR - hello error\n")
        stream.write("2026-10-26 12:00:02 - INFO - irrelevant\n")
        stream.write("2026-10-26 12:00:03 - INFO - hello again\n")
    assert messages(session.poll()) == ["hello again"]
    assert session.snapshot().returned_lines == 2


def test_requested_snapshot_size_is_not_overwritten(service, tmp_path):
    path = write_log(tmp_path)
    path.write_text("".join(f"message {i}\n" for i in range(600)))
    session = service.open_session("demo", lines=500)
    assert len(session.snapshot().logs) == 500
    with path.open("a") as stream:
        stream.write("last\n")
    assert messages(session.poll()) == ["last"]
    assert session.poll() is None


def test_snapshot_parses_only_the_requested_history_window(service, tmp_path, monkeypatch):
    path = write_log(tmp_path)
    path.write_text(''.join(f'message {i}\n' for i in range(50000)), encoding='utf-8')
    original = service_module.parse_log_line
    parsed = []

    def record_parse(line):
        parsed.append(line)
        return original(line)

    monkeypatch.setattr(service_module, 'parse_log_line', record_parse)
    session = service.open_session('demo', lines=500)
    result = session.snapshot()
    assert messages(result) == [f'message {i}' for i in range(49500, 50000)]
    assert len(parsed) == 500
    with path.open('a', encoding='utf-8') as stream:
        stream.write('next\n')
    assert messages(session.poll()) == ['next']
    assert len(parsed) == 501


def test_snapshot_reads_only_the_tail_and_keeps_byte_offsets(service, tmp_path):
    path = write_log(tmp_path)
    content = b"old message\n" * 100000 + "猫\nlast\nunfinished".encode()
    path.write_bytes(content)

    class MeteredStream(io.BytesIO):
        bytes_read = 0

        def read(self, size=-1):
            value = super().read(size)
            self.bytes_read += len(value)
            return value

        def readline(self, size=-1):
            value = super().readline(size)
            self.bytes_read += len(value)
            return value

    stream = MeteredStream(content)
    session = service.open_session("demo", lines=2)
    session.identity = (1, 2)
    result = session._read(stream, snapshot=True)
    assert [entry["message"] for entry in result] == ["猫", "last"]
    assert result[0]["id"] == f"1:2:{content.index('猫'.encode())}"
    assert session.position == len(content) - len(b"unfinished")
    assert stream.bytes_read < 150000


@pytest.mark.parametrize("padding", [0, 1, 65535, 65536, 65537, 131073])
@pytest.mark.parametrize("lines", [1, 2, 5])
def test_tail_block_boundaries_preserve_complete_nonblank_lines(service, padding, lines):
    content = (b"first\r\n" + b" " * padding + b"\n" + "猫".encode() * padding
               + b"\n\t\nlast\npartial")
    completed = [line for line in content.split(b"\n")[:-1] if line.strip()]
    expected = completed[-lines:]
    session = service.open_session("demo", lines=lines)
    session.identity = (1, 2)
    stream = io.BytesIO(content)
    result = session._read(stream, snapshot=True)
    assert [entry["message"] for entry in result] == [
        line.decode().strip() for line in expected]
    assert session.position == len(content) - len(b"partial")


def test_poll_does_not_stat_unrelated_logs(service, tmp_path, monkeypatch):
    write_log(tmp_path)
    for i in range(100):
        write_log(tmp_path, plugin_id=f"other{i}")
    session = service.open_session("demo")
    session.snapshot()
    original_stat = Path.stat

    def own_stat(path, *args, **kwargs):
        assert "Plugin_other" not in path.name
        return original_stat(path, *args, **kwargs)

    original_scandir = os.scandir

    class Entry:
        def __init__(self, entry):
            self.entry = entry
            self.name = entry.name
            self.path = entry.path

        def is_file(self, *args, **kwargs):
            assert "Plugin_other" not in self.name
            return self.entry.is_file(*args, **kwargs)

        def stat(self, *args, **kwargs):
            assert "Plugin_other" not in self.name
            return self.entry.stat(*args, **kwargs)

    @contextmanager
    def scandir(path):
        with original_scandir(path) as entries:
            yield (Entry(entry) for entry in entries)

    monkeypatch.setattr(Path, "stat", own_stat)
    monkeypatch.setattr(os, "scandir", scandir)
    assert session.poll() is None


@pytest.mark.parametrize("change", ["truncate", "replace", "rotate"])
def test_file_lifecycle_resets_session(service, tmp_path, change):
    path = write_log(tmp_path, "old long content")
    session = service.open_session("demo")
    session.snapshot()
    if change == "replace":
        replacement = tmp_path / "new"
        replacement.write_text("new\n")
        replacement.replace(path)
    elif change == "rotate":
        path.rename(path.with_suffix(".log.1"))
        path.write_text("new\n")
    else:
        path.write_text("new\n")
    packet = session.poll()
    assert packet.reset is True
    assert messages(packet) == ["new"]
    assert session.poll() is None


def test_file_appearing_and_partial_utf8_are_followed(service, tmp_path):
    session = service.open_session("demo")
    assert session.snapshot().logs == []
    path = write_log(tmp_path)
    assert session.poll().reset is True
    encoded = "猫娘\n".encode()
    with path.open("ab") as stream:
        stream.write(encoded[:2])
    assert session.poll() is None
    with path.open("ab") as stream:
        stream.write(encoded[2:])
    assert messages(session.poll()) == ["猫娘"]


def test_io_errors_are_not_reported_as_empty_logs(service, monkeypatch):
    def denied(*args):
        raise PermissionError("denied")
    monkeypatch.setattr(service, "_files", denied)
    with pytest.raises(PermissionError):
        service.get_plugin_logs(plugin_id="demo")


@pytest.mark.parametrize("stage", ["is_file", "stat"])
def test_scan_skips_entries_removed_by_rotation(service, tmp_path, monkeypatch, stage):
    gone = write_log(tmp_path, "gone")
    kept = write_log(tmp_path, "kept", suffix="20261025.log")
    info = kept.stat()
    original_scandir = os.scandir

    class Entry:
        def __init__(self, entry):
            self.entry = entry
            self.name = entry.name
            self.path = entry.path

        def is_file(self):
            if self.name == gone.name and stage == "is_file":
                raise FileNotFoundError(self.path)
            return self.entry.is_file()

        def stat(self):
            if self.name == gone.name and stage == "stat":
                raise FileNotFoundError(self.path)
            return self.entry.stat()

    @contextmanager
    def scandir(path):
        with original_scandir(path) as entries:
            yield (Entry(entry) for entry in entries)

    original_stat = Path.stat

    def unexpected_stat(path, *args, **kwargs):
        if path in (gone, kept):
            pytest.fail("Listing must use the metadata captured during scandir")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(Path, "stat", unexpected_stat)
    assert service.get_plugin_log_files("demo") == [{
        "filename": kept.name, "size": info.st_size, "modified": info.st_mtime,
        "legacy_source": False,
    }]


def test_snapshot_reselects_a_file_rotated_before_open(service, tmp_path, monkeypatch):
    path = write_log(tmp_path, "old")
    original_open = Path.open
    replacement = None

    def rotate_before_open(selected, mode="r", *args, **kwargs):
        nonlocal replacement
        if selected == path and mode == "rb":
            path.rename(path.with_suffix(".log.1"))
            replacement = write_log(tmp_path, "new", suffix="20261027.log")
            raise FileNotFoundError(selected)
        return original_open(selected, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", rotate_before_open)
    session = service.open_session("demo")
    packet = session.snapshot()
    assert messages(packet) == ["new"]
    assert packet.log_file == replacement.name
    with replacement.open("a") as stream:
        stream.write("appended\n")
    packet = session.poll()
    assert messages(packet) == ["appended"]
    assert packet.reset is False


def test_snapshot_retry_is_bounded_and_next_poll_can_recover(service, tmp_path, monkeypatch):
    path = write_log(tmp_path, "ready")
    original_open = Path.open
    attempts = 0

    def disappeared(selected, mode="r", *args, **kwargs):
        nonlocal attempts
        if selected == path and mode == "rb":
            attempts += 1
            raise FileNotFoundError(selected)
        return original_open(selected, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", disappeared)
    session = service.open_session("demo")
    packet = session.snapshot()
    assert packet.logs == []
    assert packet.log_file is None
    assert attempts == 2
    monkeypatch.setattr(Path, "open", original_open)
    recovered = session.poll()
    assert recovered.reset is True
    assert messages(recovered) == ["ready"]


@pytest.mark.parametrize("new_file", [False, True])
def test_poll_keeps_its_cursor_if_the_file_disappears_before_open(service, tmp_path, monkeypatch, new_file):
    path = write_log(tmp_path, "old")
    session = service.open_session("demo")
    session.snapshot()
    state = (session.current, session.identity, session.position, session.anchor,
             session.total_lines, session.returned_lines)
    if new_file:
        path = write_log(tmp_path, "next", suffix="20261027.log")
    else:
        with path.open("a") as stream:
            stream.write("next\n")
    original_open = Path.open

    def disappeared(selected, mode="r", *args, **kwargs):
        if selected == path and mode == "rb":
            raise FileNotFoundError(selected)
        return original_open(selected, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", disappeared)
    assert session.poll() is None
    assert (session.current, session.identity, session.position, session.anchor,
            session.total_lines, session.returned_lines) == state
    monkeypatch.setattr(Path, "open", original_open)
    packet = session.poll()
    assert messages(packet) == ["next"]
    assert packet.reset is new_file


@pytest.mark.parametrize("operation", ["snapshot", "poll"])
def test_open_permission_errors_are_still_reported(service, tmp_path, monkeypatch, operation):
    path = write_log(tmp_path)
    session = service.open_session("demo")
    session.snapshot()
    original_open = Path.open

    def denied(selected, mode="r", *args, **kwargs):
        if selected == path and mode == "rb":
            raise PermissionError("denied")
        return original_open(selected, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(PermissionError):
        getattr(session, operation)()


@pytest.mark.parametrize("line", [
    "2026-10-26 12:00:00 - [plugin.demo] - INFO - file.py:12 - historical",
    "2026-10-26 12:00:00,123 - plugin.demo - INFO - historical",
    "2026-10-26 12:00:00 - N.E.K.O.Plugin_demo-game.server - INFO - historical",
    "2026-10-26 12:00:00 - INFO - historical",
    "2026-10-26 12:00:00 INFO historical",
    "2026-10-26 12:00:00 | INFO | module:function:12 | historical",
    "2026-10-26 12:00:00 | INFO | [Plugin-demo] historical",
    "2026-10-26 12:00:00.123 | INFO | module:function:12 - historical",
    "historical",
])
def test_historical_text_remains_readable(service, tmp_path, line):
    path = write_log(tmp_path)
    path.write_text(line + "\n", encoding="utf-8")
    assert messages(service.get_plugin_logs(plugin_id="demo")) == ["historical"]


# ---------------------------------------------------------------------------
# Merged from test_logs_export_routes.py
# ---------------------------------------------------------------------------

# Test log-export route security

import pytest
from fastapi import HTTPException

from plugin.server.routes.logs import export_plugin_log_endpoint




@pytest.mark.asyncio
async def test_export_rejects_newline_in_plugin_id():
    """Reject plugin_id values containing newlines to prevent HTTP response-header injection"""
    # Test \n
    with pytest.raises(HTTPException) as exc_info:
        await export_plugin_log_endpoint("foo\n", _="test-admin")
    assert exc_info.value.status_code == 400
    assert "newline" in str(exc_info.value.detail).lower()

    # Test \r
    with pytest.raises(HTTPException) as exc_info:
        await export_plugin_log_endpoint("foo\r", _="test-admin")
    assert exc_info.value.status_code == 400
    assert "newline" in str(exc_info.value.detail).lower()

    # Test \r\n
    with pytest.raises(HTTPException) as exc_info:
        await export_plugin_log_endpoint("foo\r\n", _="test-admin")
    assert exc_info.value.status_code == 400
    assert "newline" in str(exc_info.value.detail).lower()


# ---------------------------------------------------------------------------
# Merged from test_logs_filter.py
# ---------------------------------------------------------------------------

import pytest

from plugin.server.application.logs.text import filter_logs


@pytest.mark.plugin_unit
def test_filter_logs_applies_time_range() -> None:
    logs = [
        {"timestamp": "2026-03-01 10:00:00", "level": "INFO", "message": "a"},
        {"timestamp": "2026-03-01 10:05:00", "level": "INFO", "message": "b"},
        {"timestamp": "2026-03-01 10:10:00", "level": "INFO", "message": "c"},
    ]

    filtered = filter_logs(
        logs,
        start_time="2026-03-01 10:02:00",
        end_time="2026-03-01 10:08:00",
    )

    assert [entry["message"] for entry in filtered] == ["b"]


@pytest.mark.plugin_unit
def test_filter_logs_ignores_invalid_time_filter_values() -> None:
    logs = [
        {"timestamp": "2026-03-01 10:00:00", "level": "INFO", "message": "a"},
        {"timestamp": "2026-03-01 10:05:00", "level": "INFO", "message": "b"},
    ]

    filtered = filter_logs(logs, start_time="bad-time")

    assert [entry["message"] for entry in filtered] == ["a", "b"]


@pytest.mark.plugin_unit
@pytest.mark.parametrize("search", ["ALPHA.PY", "alpha.py:7", "INFO", "2026-03-01", "ready"])
def test_viewer_search_matches_every_displayed_field_without_changing_default(search):
    entry = {"timestamp": "2026-03-01 10:00:00", "level": "INFO",
             "file": "alpha.py", "line": 7, "message": "ready"}
    assert filter_logs([entry], search=search, search_all_fields=True) == [entry]
    assert filter_logs([entry], search=search) == ([entry] if search == "ready" else [])
