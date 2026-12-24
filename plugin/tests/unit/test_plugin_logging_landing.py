"""Public logging contracts across standalone, embedded and forked hosts."""
from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path

import pytest

from plugin import logging_config as plogging
from utils.logger_config import setup_logging
from plugin.logging_layout import plugin_log_service_name, sanitize_log_identifier
from utils.logging_layout import resolve_log_directory

from tests.support.loop_waits import WaitBudget


@pytest.fixture
def isolated_log_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))
    monkeypatch.setattr("utils.logger_config._get_development_log_directory", lambda: tmp_path / "application" / "logs")
    monkeypatch.setattr("utils.logger_config._get_writable_application_directory", lambda: tmp_path / "application")
    monkeypatch.delenv("NEKO_PLUGIN_SERVICE_NAME", raising=False)
    monkeypatch.setattr(plogging, "_runtime_pid", None)
    monkeypatch.setattr(plogging, "_runtime_service", None)
    monkeypatch.setattr(plogging, "_runtime_result", None)
    from plugin._logging_runtime import all_loggers as _all_loggers
    saved = {lg: (list(lg.handlers), lg.level, lg.propagate) for lg in _all_loggers()}
    original = {h for handlers, _, _ in saved.values() for h in handlers}
    # Each case starts without a previous test's canonical project writer.
    for lg in saved:
        lg.handlers = [h for h in lg.handlers if not getattr(h, "_neko_owned", False)]
    yield tmp_path / "logs"
    created = {h for lg in _all_loggers() for h in lg.handlers
               if h not in original and getattr(h, "_neko_owned", False)}
    for lg in _all_loggers():
        lg.handlers = [h for h in lg.handlers if h not in created]
    for handler in created:
        handler.close()
    for lg, (handlers, level, propagate) in saved.items():
        lg.handlers = handlers
        lg.setLevel(level)
        lg.propagate = propagate


def _read(directory: Path, service: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in directory.glob(f"N.E.K.O_{service}_*.log"))


def test_sdk_import_and_lookup_never_initialize_handlers(isolated_log_dir, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("SDK lookup must not initialize logging")
    monkeypatch.setattr("utils.logger_config.setup_logging", forbidden)
    from plugin.sdk.shared.logging import get_sdk_logger, get_plugin_logger
    from plugin.core.plugin_logger import PluginFileLogger
    get_sdk_logger("test")
    get_plugin_logger("demo")
    manager = PluginFileLogger("demo", isolated_log_dir / "not-a-plugin-log-root")
    assert manager.get_log_directory() == isolated_log_dir / "plugin"
    assert manager.get_log_file_path().name.startswith("N.E.K.O_Plugin_demo_")
    assert not isolated_log_dir.exists()


def test_standalone_sdk_and_standard_logging_share_service(isolated_log_dir):
    early = plogging.get_logger("early")
    plogging.setup_plugin_logging("PluginServer", own_root=True)
    early.info("early-marker value={}", 42)
    logging.getLogger("runtime-test.standalone").info("stdlib-marker")
    text = _read(isolated_log_dir, "PluginServer")
    assert text.count("early-marker value=42") == 1
    assert text.count("stdlib-marker") == 1
    assert not list(isolated_log_dir.glob("N.E.K.O_Plugin_*.log"))


@pytest.mark.parametrize("message,args,expected", [
    ("progress {} at 50%", ("ready",), "progress ready at 50%"),
    ("named {state}", ({"state": "ready"},), "named ready"),
    ("standard %(state)s", ({"state": "ready"},), "standard ready"),
])
def test_sdk_preserves_legacy_format_policy(isolated_log_dir, message, args, expected):
    plogging.setup_plugin_logging("PluginServer", own_root=True)
    plogging.get_logger("format-contract").info(message, *args)
    assert _read(isolated_log_dir, "PluginServer").count(expected) == 1


def test_disabled_sdk_records_do_not_interpolate_arguments(isolated_log_dir):
    plogging.setup_plugin_logging("PluginServer", own_root=True)

    class Unrenderable:
        def __str__(self):
            pytest.fail("Disabled log arguments must stay lazy")

    adapter = plogging.get_logger("disabled-format")
    adapter.debug("unused %s", Unrenderable())
    adapter.debug("unused {}", Unrenderable())


def test_writer_reader_and_public_file_path_share_product_name(isolated_log_dir, monkeypatch):
    from plugin.core.plugin_logger import PluginFileLogger
    from plugin.server.application.logs import LogService
    from utils import logging_layout
    from utils.logger_config import RobustLoggerConfig

    monkeypatch.setattr(logging_layout, "APP_NAME", "TestProduct")
    writer = RobustLoggerConfig(app_name="TestProduct", service_name="Plugin_demo", log_subdir="plugin")
    writer.log_file.write_text("2026-10-27 12:00:00 - INFO - shared-name\n", encoding="utf-8")
    reader = LogService()
    assert [row["message"] for row in reader.get_plugin_logs(plugin_id="demo").logs] == ["shared-name"]
    assert reader.files_for_export("demo") == [writer.log_file]
    assert PluginFileLogger("demo", isolated_log_dir).get_log_file_path() == writer.log_file


def test_embedded_service_keeps_agent_handlers_and_routes_its_namespace(isolated_log_dir):
    agent, _ = setup_logging(service_name="Agent", silent=True)
    root = logging.getLogger()
    before = list(root.handlers)
    app_before = list(logging.getLogger("N.E.K.O").handlers)
    plogging.setup_plugin_logging("PluginServer", own_root=False)
    plogging.logger.info("embedded-plugin-marker")
    agent.info("agent-marker")
    logging.getLogger("runtime-test.agent-library").info("agent-library-marker")
    assert root.handlers == before
    assert logging.getLogger("N.E.K.O").handlers == app_before
    assert "embedded-plugin-marker" in _read(isolated_log_dir, "PluginServer")
    assert "embedded-plugin-marker" not in _read(isolated_log_dir, "Agent")
    # Host root policy is outside plugin ownership; embedding must preserve it.
    assert "agent-library-marker" not in _read(isolated_log_dir, "PluginServer")
    assert "agent-marker" not in _read(isolated_log_dir, "PluginServer")


def test_explicit_bootstrap_is_idempotent(isolated_log_dir):
    first = plogging.setup_plugin_logging("PluginServer", own_root=True)
    handlers = list(first[0].handlers)
    second = plogging.setup_plugin_logging("PluginServer", own_root=True)
    assert second is first
    assert list(second[0].handlers) == handlers
    plogging.logger.info("once-only-marker")
    assert _read(isolated_log_dir, "PluginServer").count("once-only-marker") == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX fork")
def test_parent_initialization_then_real_fork_rebinds_both_logger_apis(isolated_log_dir):
    plogging.setup_plugin_logging("PluginServer", own_root=True)
    inherited_sdk_logger = plogging.get_logger("early.sdk")
    logging.getLogger("runtime-test.before-fork").info("parent-marker")
    pid = os.fork()
    if pid == 0:
        try:
            from plugin.core.host import _setup_plugin_logger
            _setup_plugin_logger("demo", Path(__file__).resolve().parents[3])
            inherited_sdk_logger.info("child-sdk-marker")
            logging.getLogger("runtime-test.child-library").info("child-stdlib-marker")
            os._exit(0)
        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    parent = _read(isolated_log_dir, "PluginServer")
    child = _read(isolated_log_dir / "plugin", "Plugin_demo")
    assert "parent-marker" in parent
    assert "child-sdk-marker" not in parent
    assert "child-stdlib-marker" not in parent
    assert child.count("child-sdk-marker") == 1
    assert child.count("child-stdlib-marker") == 1
    assert "parent-marker" not in child
    plogging.logger.info("parent-after-fork-marker")
    assert "parent-after-fork-marker" in _read(isolated_log_dir, "PluginServer")


_POSIX_FORK = pytest.mark.skipif(not hasattr(os, "fork") or not hasattr(os, "mkfifo"),
                                 reason="requires POSIX fork")


@contextlib.contextmanager
def _parked_fifo_stream(path: Path):
    """Yield (stream, drain) where a parent thread holds the stream's buffer lock.

    A FIFO nobody drains blocks the raw write while BufferedWriter's internal
    lock is held, which is the state a fork may copy into a child.
    """
    import fcntl
    import select
    import threading

    os.mkfifo(path)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    readable = select.poll()  # Unlike select(), poll() has no descriptor-number limit.
    readable.register(reader, select.POLLIN)

    def drain(timeout_ms=0):
        """Read one chunk if available, keeping it in drain.received; return its size."""
        if not readable.poll(timeout_ms):
            return 0
        chunk = os.read(reader, 1 << 16)
        drain.received += chunk
        return len(chunk)

    drain.received = bytearray()

    writer = stream = None
    try:
        stream = open(path, "w", encoding="utf-8")
        # Exceed the pipe capacity (1 MiB on 64 KiB-page kernels) so the write stays parked.
        payload = 1 << 20
        if hasattr(fcntl, "F_GETPIPE_SZ"):
            payload = max(payload, 2 * fcntl.fcntl(reader, fcntl.F_GETPIPE_SZ))
        # Bind the FIFO now so a late-starting writer can never hit a restored stream.
        writer = threading.Thread(target=stream.write, args=("x" * payload,), daemon=True)
        writer.start()
        assert readable.poll(10_000), "parent writer never reached the raw write"
        yield stream, drain
    finally:
        try:
            while writer is not None and writer.is_alive():
                drain(100)
        finally:
            # Without a reader, any write still pending fails with EPIPE instead of blocking.
            os.close(reader)
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


def _run_forked(child_main, drain, hang_message):
    """Run child_main() in a fork; its return value is the exit code. Never hangs."""
    import signal
    import time

    child = os.fork()
    if child == 0:
        try:
            os._exit(child_main())
        except BaseException:  # Nothing may unwind into the parent's pytest session.
            import traceback
            traceback.print_exc()
            os._exit(1)
    try:
        deadline = time.monotonic() + 20
        while True:
            done, status = os.waitpid(child, os.WNOHANG)
            if done:
                child = None
                return os.waitstatus_to_exitcode(status)
            if time.monotonic() > deadline:
                pytest.fail(hang_message)
            drain(50)  # Child output may share the FIFO; never let it fill.
    finally:
        if child is not None:  # Timed out or interrupted: never leave the child behind.
            with contextlib.suppress(ChildProcessError):  # Already reaped.
                if os.waitpid(child, os.WNOHANG)[0] == 0:
                    os.kill(child, signal.SIGKILL)
                    os.waitpid(child, 0)


@_POSIX_FORK
def test_fork_while_parent_thread_writes_does_not_flush_inherited_file_stream(isolated_log_dir, tmp_path):
    """A child must not flush a file buffer whose lock a parent thread held at fork."""
    from plugin.core.host import _setup_plugin_logger

    plogging.setup_plugin_logging("PluginServer", own_root=True)
    logging.getLogger("runtime-test.before-fork").info("parent-marker")
    handler = plogging._active_file_handler("PluginServer")
    assert handler is not None and handler.stream is not None
    original_stream, original_max_bytes = handler.stream, handler.maxBytes

    def child_main():
        inherited = handler.stream
        _setup_plugin_logger("demo", Path(__file__).resolve().parents[3])
        logging.getLogger("runtime-test.child").info("child-marker")
        # Reading .closed takes no buffer lock; the child's descriptor is released.
        return 0 if handler.stream is None and inherited.closed else 2

    with _parked_fifo_stream(tmp_path / "parent-sink.fifo") as (fifo_stream, drain):
        try:
            handler.maxBytes = 0  # A FIFO cannot report a rollover position.
            handler.stream = fifo_stream
            code = _run_forked(child_main, drain, "child blocked flushing a file stream inherited over fork")
        finally:
            handler.stream, handler.maxBytes = original_stream, original_max_bytes
    assert code == 0
    assert _read(isolated_log_dir / "plugin", "Plugin_demo").count("child-marker") == 1
    plogging.logger.info("parent-after-fork-marker")
    assert "parent-after-fork-marker" in _read(isolated_log_dir, "PluginServer")


@_POSIX_FORK
def test_fork_while_parent_thread_writes_stdout_gives_child_fresh_std_streams(
        isolated_log_dir, tmp_path):
    """stdout shares the inherited-buffer hazard, and the child keeps writing to it."""
    import sys
    from plugin.core.host import _setup_plugin_logger

    with _parked_fifo_stream(tmp_path / "stdout.fifo") as (fifo_stream, drain):
        saved_stdout, sys.stdout = sys.stdout, fifo_stream
        console = logging.StreamHandler(fifo_stream)
        library = logging.getLogger("runtime-test.inherited-console")
        library.addHandler(console)
        try:
            def child_main():
                print("child-print-marker", flush=True)
                library.warning("child-inherited-console-marker")  # Retargeted handler.
                _setup_plugin_logger("demo", Path(__file__).resolve().parents[3])
                logging.getLogger("runtime-test.child").info("child-console-marker")
                return 0 if sys.stdout is not fifo_stream and console.stream is sys.stdout else 2

            code = _run_forked(child_main, drain, "child blocked writing to stdout inherited over fork")
            while drain():
                pass  # Collect child output still queued behind the parent's payload.
        finally:
            library.removeHandler(console)
            sys.stdout = saved_stdout
    assert code == 0
    received = bytes(drain.received)
    for marker in (b"child-print-marker", b"child-inherited-console-marker", b"child-console-marker"):
        assert received.count(marker) == 1, marker  # Console output reached the real descriptor.
    assert _read(isolated_log_dir / "plugin", "Plugin_demo").count("child-console-marker") == 1


@_POSIX_FORK
def test_fork_hook_keeps_unbuffered_std_streams():
    """python -u streams have no buffer lock; reopening them would add buffering."""
    import io
    import sys
    from plugin._logging_runtime import reopen_inherited_std_streams

    def child_main():
        unbuffered = io.TextIOWrapper(io.FileIO(os.dup(1), "w"), write_through=True)
        sys.stdout = unbuffered
        reopen_inherited_std_streams()
        return 0 if sys.stdout is unbuffered else 2

    assert _run_forked(child_main, lambda timeout_ms=0: None, "fork hook blocked") == 0


def test_public_file_logger_and_sdk_helpers_use_host_sink(isolated_log_dir):
    from plugin.core.plugin_logger import PluginFileLogger, enable_plugin_file_logging
    from plugin.sdk.shared.logging import get_plugin_logger
    plugin_id = "demo.with spaces"
    service = plugin_log_service_name(plugin_id)
    plogging.setup_plugin_logging(service, own_root=True)
    manager = PluginFileLogger(plugin_id, isolated_log_dir / "ignored-plugin-path")
    manager.setup().info("file-wrapper-marker")
    enable_plugin_file_logging(plugin_id, isolated_log_dir).warning("enable-wrapper-marker")
    get_plugin_logger(plugin_id).info("sdk-wrapper-marker")
    assert manager.get_log_directory() == isolated_log_dir / "plugin"
    assert manager.get_log_file_path().exists()
    text = manager.get_log_file_path().read_text(encoding="utf-8")
    assert "file-wrapper-marker" in text
    assert "enable-wrapper-marker" in text
    assert "sdk-wrapper-marker" in text
    assert not (isolated_log_dir / "ignored-plugin-path").exists()


def test_layout_is_pure_and_sanitization_retains_existing_names(isolated_log_dir):
    assert resolve_log_directory() == isolated_log_dir
    assert resolve_log_directory(log_subdir="plugin") == isolated_log_dir / "plugin"
    assert not isolated_log_dir.exists()
    assert sanitize_log_identifier("__demo .game--") == "demo__game"
    assert sanitize_log_identifier("x" * 100) == "x" * 51 + "_09ecb6ebc8bc"
    assert len(sanitize_log_identifier("???")) == 16
    with pytest.raises(ValueError):
        resolve_log_directory(log_subdir="../escape")


def test_explicit_bootstrap_can_take_root_after_namespace_bootstrap(isolated_log_dir):
    plogging.setup_plugin_logging("PluginServer", own_root=False)
    plogging.setup_plugin_logging("PluginServer", own_root=True)
    logging.getLogger("runtime-test.upgraded-ownership").info("captured-after-upgrade")
    assert "captured-after-upgrade" in _read(isolated_log_dir, "PluginServer")


def test_plugin_bootstrap_preserves_foreign_handlers(isolated_log_dir):
    app = logging.getLogger("N.E.K.O")
    foreign = logging.NullHandler()
    app.addHandler(foreign)
    try:
        plogging.setup_plugin_logging("Plugin_demo", own_root=True)
        plogging.setup_plugin_logging("Plugin_demo", own_root=True)
        logging.getLogger("N.E.K.O.runtime-test.shared").info("shared-after-repeat")
        assert foreign in app.handlers
        assert _read(isolated_log_dir / "plugin", "Plugin_demo").count("shared-after-repeat") == 1
    finally:
        app.removeHandler(foreign)


def test_reader_and_writer_use_identical_directory_fallback(isolated_log_dir, monkeypatch):
    from plugin.core.plugin_logger import PluginFileLogger
    from plugin.server.application.logs import LogService
    from utils.logger_config import RobustLoggerConfig
    original_probe = RobustLoggerConfig._test_directory_writable
    monkeypatch.setattr(RobustLoggerConfig, "_test_directory_writable",
                        lambda self, path: path != isolated_log_dir and original_probe(self, path))
    # A real writer probe can reject a path that a read-only access estimate
    # considers writable (for example a protected Documents directory).
    fallback_documents = isolated_log_dir.parent / "fallback-documents"
    monkeypatch.setattr(RobustLoggerConfig, "_get_documents_directory", lambda self: fallback_documents)
    _, config = plogging.setup_plugin_logging("PluginServer", own_root=False)
    plogging.get_logger("fallback-contract").info("fallback-marker")
    service = LogService()
    assert service.get_plugin_log_directory("_server") == config.log_dir
    assert config.log_dir == fallback_documents / "N.E.K.O" / "logs"
    assert "fallback-marker" in [row["message"] for row in service.get_plugin_logs(plugin_id="_server").logs]
    assert PluginFileLogger("demo", isolated_log_dir).get_log_directory() == config.log_dir / "plugin"


def test_macos_documents_ignores_linux_xdg_override(monkeypatch):
    from utils import logging_layout
    monkeypatch.setattr(logging_layout.sys, "platform", "darwin")
    monkeypatch.setenv("XDG_DOCUMENTS_DIR", "/linux-only-documents")
    assert logging_layout.documents_directory() == Path.home() / "Documents"


@pytest.mark.parametrize("template", ["external={}", "external=%s"])
def test_plugin_controls_are_escaped_after_interpolation(isolated_log_dir, capsys, template):
    plogging.setup_plugin_logging("PluginServer", own_root=True)
    adapter = plogging.get_logger("external-plugin").bind(plugin_id="demo")
    adapter.error(template, "response\x07\x1b[2J")
    console = capsys.readouterr().out
    output = _read(isolated_log_dir, "PluginServer")
    for text in (console, output):
        assert r"external=response\x07\x1b[2J" in text
        assert "\x07" not in text
        assert "\x1b" not in text


@pytest.mark.parametrize("template", ["external={}", "external=%s"])
def test_degraded_plugin_logging_escapes_controls(isolated_log_dir, capsys, template):
    isolated_log_dir.mkdir(parents=True, exist_ok=True)
    (isolated_log_dir / "plugin").write_text("blocked")
    _, config = plogging.setup_plugin_logging("Plugin_demo", own_root=True)
    assert config is None
    plogging.get_logger("external-plugin").error(template, "response\x07\x1b[2J")
    output = capsys.readouterr().err
    assert r"external=response\x07\x1b[2J" in output
    assert "\x07" not in output
    assert "\x1b" not in output


def test_plugin_logging_redacts_credentials_across_formats_and_extra(isolated_log_dir, capsys):
    assert "sk-secret-123" not in plogging._redact_sensitive("Authorization: Bearer sk-secret-123")
    assert "dXNlcjpwYXNz" not in plogging._redact_sensitive("Authorization: Basic dXNlcjpwYXNz")

    plogging.setup_plugin_logging("PluginServer", own_root=True)
    adapter = plogging.get_logger("secret-test").bind(api_key="sk-bound-secret", token_count=42)
    adapter.info("bearer: Authorization: Bearer sk-msg-secret")
    adapter.info("percent: password=%s", "pw-percent-secret")
    adapter.info("quoted-single: password='%s' tail=visible", "first private tail")
    adapter.info("quoted-escape: password='%s' after=ok", r"it\'s private tail")
    adapter.info('quoted-double: api_key="%s" user=alice', r'my \"escaped\" secret value')
    adapter.info('quoted-unclosed: token="%s', "truncated multi word secret")
    adapter.info('auth-quoted: Authorization: "Bearer quoted multi secret" ok=1')
    adapter.info('auth-bearer-quoted: Authorization: Bearer "bearer quoted secret" ok=2')
    adapter.info("brace: token={}", "tok-brace-secret")
    adapter.info("extra-call", token="tok-kw-secret")
    try:
        raise RuntimeError("boom Authorization: Bearer sk-trace-secret")
    except RuntimeError:
        adapter.exception("failed call")

    console = capsys.readouterr().out
    file_output = _read(isolated_log_dir, "PluginServer")
    for text in (console, file_output):
        for secret in (
            "sk-bound-secret",
            "sk-msg-secret",
            "pw-percent-secret",
            "first",
            "private tail",
            "escaped",
            "secret value",
            "truncated multi word secret",
            "quoted multi secret",
            "bearer quoted secret",
            "tok-brace-secret",
            "tok-kw-secret",
            "sk-trace-secret",
        ):
            assert secret not in text
        assert "tail=visible" in text
        assert "after=ok" in text
        assert "user=alice" in text
        assert "ok=1" in text
        assert "ok=2" in text
        assert "***REDACTED***" in text

    # Numeric metric keys must not be redacted by _redact_extra_mapping, while camelCase and hyphenated keys must.
    sanitized = plogging._redact_extra_mapping({
        "api_key": "sk-x",
        "x-api-key": "sk-header",
        "apiKey": "sk-camel",
        "accessToken": "tok-camel",
        "refreshToken": "ref-camel",
        "clientSecret": "sec-camel",
        "token_count": 42,
        "token-count": 17,
        "tokenCount": 99,
    })
    assert sanitized == {
        "api_key": "***REDACTED***",
        "x-api-key": "***REDACTED***",
        "apiKey": "***REDACTED***",
        "accessToken": "***REDACTED***",
        "refreshToken": "***REDACTED***",
        "clientSecret": "***REDACTED***",
        "token_count": 42,
        "token-count": 17,
        "tokenCount": 99,
    }


def test_plugin_logging_redacts_camel_extra_and_unwrapped_host_handlers(isolated_log_dir):
    import io

    stream = io.StringIO()
    host_handler = logging.StreamHandler(stream)
    host_formatter = logging.Formatter("%(accessToken)s | %(tokenCount)s | %(message)s")
    host_handler.setFormatter(host_formatter)

    service_logger = logging.getLogger("N.E.K.O.Plugin")
    old_handlers = list(service_logger.handlers)
    old_level = service_logger.level
    service_logger.addHandler(host_handler)
    service_logger.setLevel(logging.INFO)
    try:
        adapter = plogging.get_logger("host-handler-contract").bind(
            accessToken="tok-camel-secret",
            tokenCount=7,
        )
        adapter.info("connected password=%s", "pw-host-secret")
        try:
            raise RuntimeError("boom Authorization: Bearer sk-host-trace-secret")
        except RuntimeError:
            adapter.exception("host exception")

        assert host_handler.formatter is host_formatter
        assert not isolated_log_dir.exists()
        output = stream.getvalue()
        assert "tok-camel-secret" not in output
        assert "pw-host-secret" not in output
        assert "sk-host-trace-secret" not in output
        assert "***REDACTED*** | 7 | connected password=***REDACTED***" in output
        assert "Authorization=***REDACTED***" in output
    finally:
        service_logger.handlers = old_handlers
        service_logger.setLevel(old_level)


def test_degraded_plugin_logging_redacts_credentials(isolated_log_dir, capsys):
    isolated_log_dir.mkdir(parents=True, exist_ok=True)
    (isolated_log_dir / "plugin").write_text("blocked")
    _, config = plogging.setup_plugin_logging("Plugin_demo", own_root=True)
    assert config is None
    plogging.get_logger("secret-degraded").error("Authorization: Bearer sk-degraded-secret")
    output = capsys.readouterr().err
    assert "sk-degraded-secret" not in output
    assert "***REDACTED***" in output


def test_plugin_logging_recovers_after_captured_stdout_closes(isolated_log_dir, monkeypatch):
    import io
    import sys

    first_out = io.StringIO()
    second_out = io.StringIO()
    err_sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", first_out)
    monkeypatch.setattr(sys, "stderr", err_sink)

    plogging.setup_plugin_logging("PluginServer", own_root=False)
    adapter = plogging.get_logger("closed-stdout-contract")
    adapter.info("first-record")
    assert "first-record" in first_out.getvalue()

    monkeypatch.setattr(sys, "stdout", second_out)
    first_out.close()

    adapter.error("second-record")
    assert "second-record" in second_out.getvalue()
    assert err_sink.getvalue() == ""


def test_degraded_plugin_logging_recovers_after_captured_stderr_closes(isolated_log_dir, monkeypatch):
    import io
    import sys

    isolated_log_dir.mkdir(parents=True, exist_ok=True)
    (isolated_log_dir / "plugin").write_text("blocked")

    first_err = io.StringIO()
    second_err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", first_err)

    _, config = plogging.setup_plugin_logging("Plugin_demo", own_root=False)
    assert config is None
    adapter = plogging.get_logger("closed-stderr-contract")
    adapter.error("first-degraded")
    assert "first-degraded" in first_err.getvalue()

    monkeypatch.setattr(sys, "stderr", second_err)
    first_err.close()

    adapter.error("second-degraded")
    assert "second-degraded" in second_err.getvalue()
    assert "Logging error" not in second_err.getvalue()


def test_plugin_logging_redacts_failed_percent_format_and_preserves_host_format_exception(
    isolated_log_dir, monkeypatch
):
    import io
    import sys

    err_sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err_sink)
    monkeypatch.setattr(logging, "raiseExceptions", True)

    host_logger = logging.getLogger("N.E.K.O.Plugin.host_format_exc_contract")
    old_handlers = list(host_logger.handlers)
    old_level = host_logger.level
    old_propagate = host_logger.propagate
    format_exc_calls = 0
    captured_records: list[logging.LogRecord] = []
    captured_text: list[str] = []

    class HostFormatter(logging.Formatter):
        def formatException(self, ei):
            nonlocal format_exc_calls
            format_exc_calls += 1
            return "HOST_HIDDEN_TRACEBACK"

    class HostCapture(logging.Handler):
        def emit(self, record):
            captured_records.append(record)
            captured_text.append(self.format(record))

    handler = HostCapture()
    handler.setFormatter(HostFormatter("%(message)s | %(asctime)s"))
    host_logger.handlers = [handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("host_format_exc_contract")

        adapter.info("password=%s count=%d", "pw-private", "invalid")
        adapter.info("user count=%d note=%s", "invalid", "token=tok-arg-secret")
        assert "pw-private" not in err_sink.getvalue()
        assert "tok-arg-secret" not in err_sink.getvalue()
        assert all("pw-private" not in line and "tok-arg-secret" not in line for line in captured_text)

        marker = object()
        adapter.info("value=%s", marker)
        assert captured_records[-1].msg == "value=%s"
        assert captured_records[-1].args == (marker,)

        try:
            raise RuntimeError("plain failure")
        except RuntimeError:
            adapter.error("plain exc", exc_info=True)
        assert format_exc_calls == 1
        assert "HOST_HIDDEN_TRACEBACK" in captured_text[-1]

        try:
            raise RuntimeError("Authorization: Bearer private-token alice@example.com")
        except RuntimeError:
            adapter.error("secret exc", exc_info=True)
        assert format_exc_calls == 2
        assert "HOST_HIDDEN_TRACEBACK" in captured_text[-1]
        assert "private-token" not in captured_text[-1]
        assert "alice@example.com" not in captured_text[-1]
    finally:
        host_logger.handlers = old_handlers
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate

    default_logger = logging.getLogger("N.E.K.O.Plugin.host_default_exc_contract")
    old_d_handlers = list(default_logger.handlers)
    old_d_level = default_logger.level
    old_d_propagate = default_logger.propagate
    default_text: list[str] = []

    class DefaultCapture(logging.Handler):
        def emit(self, record):
            default_text.append(self.format(record))

    default_handler = DefaultCapture()
    default_handler.setFormatter(logging.Formatter("%(message)s"))
    default_logger.handlers = [default_handler]
    default_logger.setLevel(logging.INFO)
    default_logger.propagate = False
    try:
        default_adapter = plogging.get_logger("host_default_exc_contract")
        try:
            raise RuntimeError("Authorization: Bearer sk-tb-secret")
        except RuntimeError:
            default_adapter.error("default handler exc", exc_info=True)
        assert "sk-tb-secret" not in default_text[-1]
        assert "Authorization=***REDACTED***" in default_text[-1]
    finally:
        default_logger.handlers = old_d_handlers
        default_logger.setLevel(old_d_level)
        default_logger.propagate = old_d_propagate


def test_plugin_logging_dual_handler_critical_hiding_and_error_redaction(
    isolated_log_dir,
):
    host_logger = logging.getLogger("N.E.K.O.Plugin.dual_handler_exc_contract")
    old_handlers = list(host_logger.handlers)
    old_level = host_logger.level
    old_propagate = host_logger.propagate
    critical_text: list[str] = []
    error_text: list[str] = []

    class HostFormatter(logging.Formatter):
        def formatException(self, ei):
            return "HOST_HIDDEN_TRACEBACK"

    class CaptureHandler(logging.Handler):
        def __init__(self, sink: list[str]) -> None:
            super().__init__()
            self._sink = sink

        def emit(self, record):
            self._sink.append(self.format(record))

    critical_formatter = HostFormatter("%(message)s")
    critical_handler = CaptureHandler(critical_text)
    critical_handler.setLevel(logging.CRITICAL)
    critical_handler.setFormatter(critical_formatter)

    error_formatter = logging.Formatter("%(message)s")
    error_handler = CaptureHandler(error_text)
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(error_formatter)

    host_logger.handlers = [critical_handler, error_handler]
    host_logger.setLevel(logging.ERROR)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("dual_handler_exc_contract")

        try:
            try:
                raise ValueError("token=inner-secret")
            except ValueError as inner:
                err = RuntimeError("Authorization: Bearer private-token")
                err.add_note("password=note-secret")
                raise err from inner
        except RuntimeError:
            adapter.error("err with secret", exc_info=True)

        assert critical_text == []
        assert len(error_text) == 1
        assert "Authorization=***REDACTED***" in error_text[0]
        assert "token=***REDACTED***" in error_text[0]
        assert "password=***REDACTED***" in error_text[0]
        assert "private-token" not in error_text[0]
        assert "inner-secret" not in error_text[0]
        assert "note-secret" not in error_text[0]

        try:
            raise RuntimeError("Authorization: Bearer private-token alice@example.com")
        except RuntimeError:
            adapter.critical("crit with secret", exc_info=True)

        assert len(critical_text) == 1
        assert "HOST_HIDDEN_TRACEBACK" in critical_text[0]
        assert "private-token" not in critical_text[0]
        assert "alice@example.com" not in critical_text[0]
        assert len(error_text) == 2
        assert "private-token" not in error_text[1]
        assert "Authorization=***REDACTED***" in error_text[1]

        # Reverse order: error_handler runs first, critical_handler must still hide via HostFormatter.
        host_logger.handlers = [error_handler, critical_handler]
        try:
            raise RuntimeError("Authorization: Bearer private-token alice@example.com")
        except RuntimeError:
            adapter.critical("crit reverse order", exc_info=True)

        assert len(critical_text) == 2
        assert "HOST_HIDDEN_TRACEBACK" in critical_text[1]
        assert "private-token" not in critical_text[1]
        assert "alice@example.com" not in critical_text[1]
        assert len(error_text) == 3
        assert "private-token" not in error_text[2]
        assert "Authorization=***REDACTED***" in error_text[2]
        assert critical_handler.formatter is critical_formatter
        assert error_handler.formatter is error_formatter
    finally:
        host_logger.handlers = old_handlers
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_preserves_errno_hiding_socket_pickle_and_truncated_arg_handle_error(
    isolated_log_dir, monkeypatch
):
    import io
    import logging.handlers
    import pickle
    import sys

    host_logger = logging.getLogger("N.E.K.O.Plugin.round6_exc_socket_contract")
    old_handlers = list(host_logger.handlers)
    old_level = host_logger.level
    old_propagate = host_logger.propagate
    errno_text: list[str] = []
    sent_pickles: list[bytes] = []

    class ErrnoHostFormatter(logging.Formatter):
        def formatException(self, ei):
            exc = ei[1]
            if isinstance(exc, PermissionError) and exc.errno == 13:
                return "HOST_ERRNO13_HIDDEN"
            return super().formatException(ei)

    class HttpErrnoHostFormatter(logging.Formatter):
        def formatException(self, ei):
            exc = ei[1]
            if isinstance(exc, PermissionError) and exc.errno == 13:
                return "HTTP_ERRNO13_HIDDEN"
            return super().formatException(ei)

    class ErrnoCaptureHandler(logging.Handler):
        def emit(self, record):
            errno_text.append(self.format(record))

    class CapturingSocketHandler(logging.handlers.SocketHandler):
        def send(self, s):
            sent_pickles.append(s)

    errno_handler = ErrnoCaptureHandler()
    errno_handler.setFormatter(ErrnoHostFormatter("%(message)s"))
    socket_handler = CapturingSocketHandler("127.0.0.1", 0)
    socket_handler.setFormatter(logging.Formatter("%(message)s"))

    host_logger.handlers = [errno_handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("round6_exc_socket_contract")

        try:
            raise PermissionError(13, "Authorization: Bearer perm-secret")
        except PermissionError:
            adapter.error("permission failure", exc_info=True)
        assert "HOST_ERRNO13_HIDDEN" in errno_text[-1]
        assert "perm-secret" not in errno_text[-1]

        sibling_seen: list[str] = []

        class SiblingCapture(logging.Handler):
            def emit(self, record):
                sibling_seen.append(self.format(record))

        sibling_handler = SiblingCapture()
        sibling_handler.setFormatter(ErrnoHostFormatter("%(message)s"))
        host_logger.handlers = [socket_handler, sibling_handler]

        try:
            raise RuntimeError("plain socket err")
        except RuntimeError:
            adapter.error("plain socket", exc_info=True)
        plain_dict = pickle.loads(sent_pickles[-1][4:])
        assert plain_dict["exc_text"]
        assert "RuntimeError: plain socket err" in plain_dict["exc_text"]

        try:
            raise PermissionError(13, "Authorization: Bearer sock-secret")
        except PermissionError:
            adapter.error("secret socket", exc_info=True)
        secret_dict = pickle.loads(sent_pickles[-1][4:])
        assert secret_dict["exc_text"]
        assert "Authorization=***REDACTED***" in secret_dict["exc_text"]
        assert "sock-secret" not in secret_dict["exc_text"]
        # SocketHandler's exc_text must remain isolated from subsequent handlers.
        assert "HOST_ERRNO13_HIDDEN" in sibling_seen[-1]
        assert "sock-secret" not in sibling_seen[-1]

        err_sink = io.StringIO()
        monkeypatch.setattr(sys, "stderr", err_sink)
        monkeypatch.setattr(logging, "raiseExceptions", True)

        class BrokenStream:
            def write(self, _s):
                raise OSError("broken pipe")

            def flush(self):
                pass

        broken_handler = logging.StreamHandler(BrokenStream())
        host_logger.handlers = [broken_handler]
        trunc_payload = "token=" + "trunc-secret"
        adapter.info("%.3s", trunc_payload)
        stderr_out = err_sink.getvalue()
        assert "Arguments: ()" in stderr_out
        assert "trunc-secret" not in stderr_out
    finally:
        socket_handler.close()
        host_logger.handlers = old_handlers
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_redacts_non_str_socket_msgs_stdlib_extras_http_and_error_chains(
    isolated_log_dir, monkeypatch
):
    import io
    import logging.handlers
    import pickle
    import sys
    from types import MappingProxyType
    import urllib.parse

    host_logger = logging.getLogger("N.E.K.O.Plugin.round7_redaction_contract")
    old_handlers = list(host_logger.handlers)
    old_level = host_logger.level
    old_propagate = host_logger.propagate

    class CapturingSocketHandler(logging.handlers.SocketHandler):
        def __init__(self) -> None:
            super().__init__("127.0.0.1", 0)
            self.sent: list[bytes] = []

        def send(self, s):
            self.sent.append(s)

    class ErrnoHostFormatter(logging.Formatter):
        def formatException(self, ei):
            exc = ei[1]
            if isinstance(exc, PermissionError) and exc.errno == 13:
                return "HOST_ERRNO13_HIDDEN"
            return super().formatException(ei)

    class HttpErrnoHostFormatter(logging.Formatter):
        def formatException(self, ei):
            exc = ei[1]
            if isinstance(exc, PermissionError) and exc.errno == 13:
                return "HTTP_ERRNO13_HIDDEN"
            return super().formatException(ei)

    sibling_text: list[str] = []

    class SiblingCapture(logging.Handler):
        def emit(self, record):
            sibling_text.append(self.format(record))

    socket_handler = CapturingSocketHandler()
    socket_handler.setFormatter(logging.Formatter("%(message)s"))
    sibling_handler = SiblingCapture()
    sibling_handler.setFormatter(ErrnoHostFormatter("%(message)s"))

    http_requests: list[tuple[str, str, bytes]] = []

    class DummyHTTPConnection:
        def __init__(self) -> None:
            self._method = ""
            self._url = ""

        def putrequest(self, method, url):
            self._method = method
            self._url = url

        def putheader(self, _k, _v):
            pass

        def endheaders(self):
            pass

        def send(self, data):
            http_requests.append((self._method, self._url, data))

        def getresponse(self):
            return None

    class CapturingHTTPHandler(logging.handlers.HTTPHandler):
        def getConnection(self, _host, _secure):
            return DummyHTTPConnection()

    http_handler = CapturingHTTPHandler("127.0.0.1:0", "/log", method="POST")

    host_logger.handlers = [socket_handler, sibling_handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("round7_redaction_contract")

        # Finding 1: non-string msg objects serialized by SocketHandler.
        adapter.info(RuntimeError("token=demo-value"))
        pkt1 = pickle.loads(socket_handler.sent[-1][4:])
        assert pkt1["msg"] == "token=***REDACTED***"
        assert "demo-value" not in pkt1["msg"]

        adapter.info({"x-api-key": "sk-direct-dict"})
        pkt2 = pickle.loads(socket_handler.sent[-1][4:])
        assert "***REDACTED***" in pkt2["msg"]
        assert "sk-direct-dict" not in pkt2["msg"]

        adapter.info(RuntimeError("plain socket message"))
        pkt3 = pickle.loads(socket_handler.sent[-1][4:])
        assert pkt3["msg"] == "plain socket message"

        try:
            raise PermissionError(13, "Authorization: Bearer combo-exc")
        except PermissionError:
            adapter.info(RuntimeError("token=combo-msg"), exc_info=True)
        pkt4 = pickle.loads(socket_handler.sent[-1][4:])
        assert pkt4["msg"] == "token=***REDACTED***"
        assert "combo-msg" not in pkt4["msg"]
        assert pkt4["exc_text"]
        assert "combo-exc" not in pkt4["exc_text"]
        assert "HOST_ERRNO13_HIDDEN" in sibling_text[-1]
        assert "combo-exc" not in sibling_text[-1]
        assert "token=***REDACTED***" in sibling_text[-1]

        # Finding 2A: handleError exception-chain redaction and SocketHandler recovery.
        err_sink = io.StringIO()
        monkeypatch.setattr(sys, "stderr", err_sink)
        monkeypatch.setattr(logging, "raiseExceptions", True)

        class BrokenStream:
            def write(self, _s):
                raise OSError("broken pipe")

            def flush(self):
                pass

        broken_handler = logging.StreamHandler(BrokenStream())
        host_logger.handlers = [broken_handler]

        try:
            raise RuntimeError("Authorization: Bearer chain-secret")
        except RuntimeError:
            adapter.exception("write fail")
        chain_err = err_sink.getvalue()
        assert "OSError: broken pipe" in chain_err
        assert "Authorization=***REDACTED***" in chain_err
        assert "chain-secret" not in chain_err

        err_sink.seek(0)
        err_sink.truncate(0)
        try:
            raise RuntimeError("plain context error")
        except RuntimeError:
            adapter.exception("plain fail")
        plain_err = err_sink.getvalue()
        assert "RuntimeError: plain context error" in plain_err
        assert "OSError: broken pipe" in plain_err

        class FailingSocketHandler(logging.handlers.SocketHandler):
            def send(self, _s):
                raise OSError("sock send failed")

        class DummySock:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        err_sink.seek(0)
        err_sink.truncate(0)
        sock_recover = FailingSocketHandler("127.0.0.1", 0)
        sock_recover.closeOnError = True
        dummy_sock = DummySock()
        sock_recover.sock = dummy_sock
        host_logger.handlers = [sock_recover]
        try:
            raise RuntimeError("token=sock-ctx-secret")
        except RuntimeError:
            adapter.exception("sock fail close")
        assert dummy_sock.closed is True
        assert sock_recover.sock is None
        assert err_sink.getvalue() == ""
        sock_recover.close()

        err_sink.seek(0)
        err_sink.truncate(0)
        sock_report = FailingSocketHandler("127.0.0.1", 0)
        sock_report.closeOnError = False
        host_logger.handlers = [sock_report]
        try:
            raise RuntimeError("token=sock-ctx-secret")
        except RuntimeError:
            adapter.exception("sock fail err")
        sock_err = err_sink.getvalue()
        assert "OSError: sock send failed" in sock_err
        assert "token=***REDACTED***" in sock_err
        assert "sock-ctx-secret" not in sock_err
        sock_report.close()

        # Finding 2B: HTTPHandler omits raw exc_info and preserves sibling formatException hiding.
        host_logger.handlers = [http_handler, sibling_handler]
        try:
            raise PermissionError(13, "Authorization: Bearer http-secret")
        except PermissionError:
            adapter.error("http err", exc_info=True)
        body1 = http_requests[-1][2].decode("utf-8")
        form1 = dict(urllib.parse.parse_qsl(body1, keep_blank_values=True))
        assert "http-secret" not in body1
        assert form1["exc_info"] == "None"
        assert "Authorization=***REDACTED***" in form1["exc_text"]
        assert "_neko_plugin_redact" not in form1
        assert "HOST_ERRNO13_HIDDEN" in sibling_text[-1]
        assert "http-secret" not in sibling_text[-1]

        http_handler.setFormatter(HttpErrnoHostFormatter("%(message)s"))
        before_sibling = len(sibling_text)
        try:
            raise PermissionError(13, "Authorization: Bearer http-secret-2")
        except PermissionError:
            adapter.error("http err 2", exc_info=True)
        body2 = http_requests[-1][2].decode("utf-8")
        form2 = dict(urllib.parse.parse_qsl(body2, keep_blank_values=True))
        assert "http-secret-2" not in body2
        assert form2["exc_info"] == "None"
        assert form2["exc_text"] == "HTTP_ERRNO13_HIDDEN"
        assert "_neko_plugin_redact" not in form2
        assert len(sibling_text) == before_sibling + 1
        assert "HOST_ERRNO13_HIDDEN" in sibling_text[-1]
        assert "HTTP_ERRNO13_HIDDEN" not in sibling_text[-1]
        assert "http-secret-2" not in sibling_text[-1]

        # Finding 3: stdlib logger calls with extra={} bypassing adapter.
        stdlib_lines: list[str] = []

        class StdlibCapture(logging.Handler):
            def emit(self, record):
                stdlib_lines.append(self.format(record))

        stdlib_handler = StdlibCapture()
        stdlib_handler.setFormatter(
            logging.Formatter("%(accessToken)s | %(x-api-key)s | %(tokenCount)s | %(note)s | %(message)s")
        )
        host_logger.handlers = [stdlib_handler]
        adapter.info("init-filter-only", extra={"accessToken": "init", "x-api-key": "init", "tokenCount": 0, "note": "ok"})
        logging.getLogger("N.E.K.O.Plugin.round7_redaction_contract").info(
            "stdlib msg",
            extra={
                "accessToken": "tok-stdlib-secret",
                "x-api-key": "sk-stdlib-hdr",
                "tokenCount": 7,
                "note": "token=inline-stdlib",
            },
        )
        assert "tok-stdlib-secret" not in stdlib_lines[-1]
        assert "sk-stdlib-hdr" not in stdlib_lines[-1]
        assert "inline-stdlib" not in stdlib_lines[-1]
        assert "***REDACTED*** | ***REDACTED*** | 7 | token=***REDACTED*** | stdlib msg" in stdlib_lines[-1]

        # Finding 4: pre-mask mapping args before %-interpolation & preserve clean MappingProxyType.
        records_seen: list[logging.LogRecord] = []
        formatted_seen: list[str] = []

        class RecordAndTextCapture(logging.Handler):
            def emit(self, record):
                records_seen.append(record)
                formatted_seen.append(self.format(record))

        rec_handler = RecordAndTextCapture()
        rec_handler.setFormatter(logging.Formatter("%(message)s"))
        host_logger.handlers = [rec_handler]

        adapter.info("key=%(api_key)s count=%(tokenCount)d", {"api_key": "sk-map-secret", "tokenCount": 42})
        assert formatted_seen[-1] == "key=***REDACTED*** count=42"
        assert "sk-map-secret" not in formatted_seen[-1]

        adapter.info("key=%(api_key)s", MappingProxyType({"api_key": "sk-proxy-secret"}))
        assert formatted_seen[-1] == "key=***REDACTED***"
        assert "sk-proxy-secret" not in formatted_seen[-1]

        err_sink.seek(0)
        err_sink.truncate(0)
        before_count = len(formatted_seen)
        adapter.info("key=%(api_key)d", {"api_key": 987654})
        assert len(formatted_seen) == before_count + 1
        assert formatted_seen[-1] == "key=%(api_key)d"
        assert "987654" not in formatted_seen[-1]
        assert "987654" not in err_sink.getvalue()

        host_logger.handlers = [broken_handler]
        err_sink.seek(0)
        err_sink.truncate(0)
        zero_width_payload = "zero-width-" + "secret"
        adapter.info("password=%.0s", zero_width_payload)
        zero_err = err_sink.getvalue()
        assert "Arguments: ()" in zero_err
        assert zero_width_payload not in zero_err

        host_logger.handlers = [rec_handler]
        clean_mapping = MappingProxyType({"x": "ok"})
        adapter.info("value=%(x)s {literal}", clean_mapping)
        assert records_seen[-1].msg == "value=%(x)s {literal}"
        assert records_seen[-1].args is clean_mapping

        cyclic: dict[str, object] = {"api_key": "sk-cycle"}
        cyclic["self"] = cyclic
        masked_cyclic = plogging._redact_extra_mapping(cyclic)
        assert masked_cyclic["api_key"] == "***REDACTED***"
        assert masked_cyclic["self"] is masked_cyclic

        # Non-string extra keys must not trigger AttributeError in filter.
        records_seen.clear()
        adapter.info("ready", extra={7: "ok", 8: "token=int-key-secret"})
        assert records_seen[-1].__dict__[7] == "ok"
        assert records_seen[-1].__dict__[8] == "token=***REDACTED***"
        assert "int-key-secret" not in formatted_seen[-1]

        records_seen.clear()
        logging.getLogger("N.E.K.O.Plugin.round7_redaction_contract").info(
            "stdlib int key",
            extra={7: "ok", 8: "token=stdlib-int-secret"},
        )
        assert records_seen[-1].__dict__[7] == "ok"
        assert records_seen[-1].__dict__[8] == "token=***REDACTED***"
        assert "stdlib-int-secret" not in formatted_seen[-1]

        # HTTPHandler returning a 2-tuple sequence must sanitize pairs and keep order/duplicates.
        seq_requests: list[bytes] = []

        class SequenceHTTPConnection:
            def putrequest(self, _method, _url):
                pass

            def putheader(self, _k, _v):
                pass

            def endheaders(self):
                pass

            def send(self, data):
                seq_requests.append(data)

            def getresponse(self):
                return None

        class SequenceHTTPHandler(logging.handlers.HTTPHandler):
            def getConnection(self, _host, _secure):
                return SequenceHTTPConnection()

            def mapLogRecord(self, record):
                return [
                    ("tag", "a"),
                    ("tag", "b"),
                    ("error", record.exc_info),
                    ("accessToken", "tok-seq-secret"),
                    ("_neko_plugin_redact", True),
                ]

        seq_http_handler = SequenceHTTPHandler("127.0.0.1:0", "/log", method="POST")
        seq_http_handler.setFormatter(HttpErrnoHostFormatter("%(message)s"))
        host_logger.handlers = [seq_http_handler, sibling_handler]
        before_sibling = len(sibling_text)
        try:
            try:
                raise PermissionError(13, "Authorization: Bearer http-seq-secret")
            except PermissionError:
                adapter.error("http seq err", exc_info=True)
            seq_body = seq_requests[-1].decode("utf-8")
            seq_pairs = urllib.parse.parse_qsl(seq_body, keep_blank_values=True)
            assert "tok-seq-secret" not in seq_body
            assert "http-seq-secret" not in seq_body
            assert seq_pairs == [
                ("tag", "a"),
                ("tag", "b"),
                ("error", "HTTP_ERRNO13_HIDDEN"),
                ("accessToken", "***REDACTED***"),
            ]
            assert len(sibling_text) == before_sibling + 1
            assert "HOST_ERRNO13_HIDDEN" in sibling_text[-1]
            assert "HTTP_ERRNO13_HIDDEN" not in sibling_text[-1]
            assert "http-seq-secret" not in sibling_text[-1]
        finally:
            seq_http_handler.close()

        # Findings 7 & 8: bytes keys and bytes text values in HTTPHandler.mapLogRecord.
        bytes_requests: list[bytes] = []

        class BytesHTTPConnection:
            def putrequest(self, _method, _url):
                pass

            def putheader(self, _k, _v):
                pass

            def endheaders(self):
                pass

            def send(self, data):
                bytes_requests.append(data)

            def getresponse(self):
                return None

        class BytesHTTPHandler(logging.handlers.HTTPHandler):
            def getConnection(self, _host, _secure):
                return BytesHTTPConnection()

            def mapLogRecord(self, _record):
                return [
                    (b"accessToken", b"tok-bytes-secret"),
                    (b"tokenCount", b"7"),
                    ("detail", b"token=bytes-val-secret"),
                    ("nested", (b"password=nested-bytes-secret", b"plain-bytes")),
                    ("plain", b"hello-bytes"),
                    ("raw_bin", b"\x80\x81\xfe\xff"),
                    (b"_neko_plugin_redact", True),
                ]

        bytes_http_handler = BytesHTTPHandler("127.0.0.1:0", "/log", method="POST")
        host_logger.handlers = [bytes_http_handler]
        try:
            adapter.info("bytes http payload")
            bytes_body = bytes_requests[-1].decode("utf-8")
            assert "tok-bytes-secret" not in bytes_body
            assert "bytes-val-secret" not in bytes_body
            assert "nested-bytes-secret" not in bytes_body
            assert "_neko_plugin_redact" not in bytes_body
            assert "raw_bin=%80%81%FE%FF" in bytes_body
            bytes_pairs = urllib.parse.parse_qsl(bytes_body, keep_blank_values=True)
            assert bytes_pairs == [
                ("accessToken", "***REDACTED***"),
                ("tokenCount", "7"),
                ("detail", "token=***REDACTED***"),
                ("nested", str((b"password=***REDACTED***", b"plain-bytes"))),
                ("plain", "hello-bytes"),
                ("raw_bin", "\ufffd\ufffd\ufffd\ufffd"),
            ]
        finally:
            bytes_http_handler.close()
    finally:
        socket_handler.close()
        http_handler.close()
        host_logger.handlers = old_handlers
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_memory_handler_protects_target_swapped_before_flush(isolated_log_dir):
    import io
    import logging.handlers

    host_logger = logging.getLogger("N.E.K.O.Plugin.memory_target_swap_contract")
    old_handlers = list(host_logger.handlers)
    old_level = host_logger.level
    old_propagate = host_logger.propagate

    class MemoryErrnoHostFormatter(logging.Formatter):
        def formatException(self, ei):
            exc = ei[1]
            if isinstance(exc, PermissionError) and exc.errno == 13:
                return "HOST_MEM_HIDDEN"
            return super().formatException(ei)

    stream_a = io.StringIO()
    stream_b = io.StringIO()
    stream_c = io.StringIO()
    stream_d = io.StringIO()
    target_a = logging.StreamHandler(stream_a)
    target_b = logging.StreamHandler(stream_b)
    target_c = logging.StreamHandler(stream_c)
    target_c.setFormatter(MemoryErrnoHostFormatter("%(message)s"))
    target_d = logging.StreamHandler(stream_d)

    mem_handler = logging.handlers.MemoryHandler(
        capacity=10,
        flushLevel=logging.CRITICAL,
        target=target_a,
    )
    host_logger.handlers = [mem_handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("memory_target_swap_contract")
        try:
            raise PermissionError(13, "Authorization: Bearer mem-secret")
        except PermissionError:
            adapter.error("buffered error", exc_info=True)

        assert stream_a.getvalue() == ""
        mem_handler.setTarget(target_b)
        mem_handler.flush()
        out_b = stream_b.getvalue()
        assert "mem-secret" not in out_b
        assert "Authorization=***REDACTED***" in out_b

        try:
            raise PermissionError(13, "Authorization: Bearer mem-secret-2")
        except PermissionError:
            adapter.error("buffered error 2", exc_info=True)
        mem_handler.target = target_c
        mem_handler.flush()
        out_c = stream_c.getvalue()
        assert "mem-secret-2" not in out_c
        assert "HOST_MEM_HIDDEN" in out_c

        try:
            raise PermissionError(13, "Authorization: Bearer mem-secret-3")
        except PermissionError:
            adapter.error("buffered error 3", exc_info=True)
        mem_handler.setTarget(target=target_d)
        mem_handler.flush()
        out_d = stream_d.getvalue()
        assert "mem-secret-3" not in out_d
        assert "Authorization=***REDACTED***" in out_d
    finally:
        mem_handler.close()
        target_a.close()
        target_b.close()
        target_c.close()
        target_d.close()
        host_logger.handlers = old_handlers
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_redacts_direct_stdlib_child_logger_without_adapter(isolated_log_dir):
    import io

    base_logger = logging.getLogger("N.E.K.O.Plugin_direct_child_r10")
    child_logger = logging.getLogger("N.E.K.O.Plugin_direct_child_r10.sub.module")
    unrelated_logger = logging.getLogger("unrelated_host_r10")

    saved_state = {
        lg: (list(lg.handlers), list(lg.filters), lg.level, lg.propagate)
        for lg in (base_logger, child_logger, unrelated_logger)
    }

    pre_buf = io.StringIO()
    pre_handler = logging.StreamHandler(pre_buf)
    pre_handler.setFormatter(logging.Formatter("%(accessToken)s | %(note)s | %(message)s"))

    unrelated_buf = io.StringIO()
    unrelated_handler = logging.StreamHandler(unrelated_buf)
    unrelated_handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    base_logger.handlers = [pre_handler]
    base_logger.setLevel(logging.INFO)
    base_logger.propagate = False

    unrelated_logger.handlers = [unrelated_handler]
    unrelated_logger.setLevel(logging.INFO)
    unrelated_logger.propagate = False

    try:
        plogging.setup_plugin_logging("Plugin_direct_child_r10", own_root=False)
        child_logger.setLevel(logging.INFO)
        child_logger.propagate = True

        child_logger.info(
            "hello",
            extra={
                "accessToken": "tok-child-secret",
                "note": "token=inline-child-secret",
            },
        )
        try:
            raise PermissionError(13, "Authorization: Bearer child-exc-secret")
        except PermissionError:
            child_logger.error(
                "err token=body-child-secret",
                exc_info=True,
                extra={"accessToken": "tok-err-child-secret", "note": "token=err-note-secret"},
            )

        direct_record = logging.LogRecord(
            child_logger.name,
            logging.INFO,
            "child.py",
            1,
            "direct format token=fmt-child-secret",
            (),
            None,
        )
        direct_record.accessToken = "tok-fmt-child-secret"
        direct_record.note = "ok"
        direct_formatted = pre_handler.format(direct_record)
        assert "tok-fmt-child-secret" not in direct_formatted
        assert "fmt-child-secret" not in direct_formatted
        assert "***REDACTED*** | ok | direct format token=***REDACTED***" in direct_formatted

        pre_out = pre_buf.getvalue()
        assert "tok-child-secret" not in pre_out
        assert "inline-child-secret" not in pre_out
        assert "tok-err-child-secret" not in pre_out
        assert "err-note-secret" not in pre_out
        assert "child-exc-secret" not in pre_out
        assert "body-child-secret" not in pre_out
        assert "***REDACTED*** | token=***REDACTED*** | hello" in pre_out
        assert "***REDACTED*** | token=***REDACTED*** | err token=***REDACTED***" in pre_out
        assert "Authorization=***REDACTED***" in pre_out

        plugin_log_dir = isolated_log_dir / "plugin"
        file_text = _read(plugin_log_dir, "Plugin_direct_child_r10")
        assert "tok-child-secret" not in file_text
        assert "inline-child-secret" not in file_text
        assert "child-exc-secret" not in file_text
        assert "body-child-secret" not in file_text
        assert "err token=***REDACTED***" in file_text
        assert "Authorization=***REDACTED***" in file_text

        unrelated_logger.info("host msg", extra={"accessToken": "host-keep-secret"})
        assert "host-keep-secret | host msg" in unrelated_buf.getvalue()
    finally:
        pre_handler.close()
        unrelated_handler.close()
        for lg, (handlers, filters, level, propagate) in saved_state.items():
            saved_set = set(handlers)
            for attached in list(lg.handlers):
                if attached not in saved_set and getattr(attached, "_neko_owned", False):
                    attached.close()
            lg.handlers = handlers
            lg.filters = filters
            lg.setLevel(level)
            lg.propagate = propagate


def test_plugin_logging_redacts_sensitive_fields_added_by_host_handler_filter(isolated_log_dir):
    import io
    from types import MappingProxyType

    host_logger = logging.getLogger("N.E.K.O.Plugin.round11_handler_filter_contract")
    saved = (
        list(host_logger.handlers),
        list(host_logger.filters),
        host_logger.level,
        host_logger.propagate,
    )

    out_buf = io.StringIO()
    handler = logging.StreamHandler(out_buf)
    handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    class InjectSecretFilter(logging.Filter):
        def filter(self, record):
            if not getattr(record, "_skip_inject", False):
                record.accessToken = "handler-filter-secret"
            return True

    handler.addFilter(InjectSecretFilter())

    clean_records: list[logging.LogRecord] = []

    class CleanCapture(logging.Handler):
        def emit(self, record):
            clean_records.append(record)

    clean_handler = CleanCapture()
    clean_handler.setFormatter(logging.Formatter("%(message)s"))

    host_logger.handlers = [handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("round11_handler_filter_contract")
        adapter.info("hello", extra={"accessToken": "initial-secret"})
        out = out_buf.getvalue()
        assert "handler-filter-secret" not in out
        assert "initial-secret" not in out
        assert "***REDACTED*** | hello" in out

        host_logger.handlers = [clean_handler]
        clean_mapping = MappingProxyType({"x": "ok"})
        adapter.info("value=%(x)s", clean_mapping)
        assert clean_records[-1].msg == "value=%(x)s"
        assert clean_records[-1].args is clean_mapping
    finally:
        handler.close()
        clean_handler.close()
        old_handlers, old_filters, old_level, old_propagate = saved
        host_logger.handlers = old_handlers
        host_logger.filters = old_filters
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_preserves_non_sensitive_extra_container_types(isolated_log_dir):
    from collections import OrderedDict, namedtuple
    import io
    from types import MappingProxyType

    Point = namedtuple("Point", ["x", "y"])

    class TaggedList(list):
        pass

    host_logger = logging.getLogger("N.E.K.O.Plugin.round12_extra_type_contract")
    saved = (
        list(host_logger.handlers),
        list(host_logger.filters),
        host_logger.level,
        host_logger.propagate,
    )
    records_seen: list[logging.LogRecord] = []
    rendered_lines: list[str] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record):
            records_seen.append(record)
            rendered_lines.append(self.format(record))

    capture = CaptureHandler()
    capture.setFormatter(logging.Formatter("%(point)s | %(cfg)s | %(ordered)s | %(tags)s | %(nested)s"))
    buf = io.StringIO()
    stream_handler = logging.StreamHandler(buf)
    stream_handler.setFormatter(capture.formatter)

    host_logger.handlers = [capture, stream_handler]
    host_logger.setLevel(logging.INFO)
    host_logger.propagate = False
    try:
        adapter = plogging.get_logger("round12_extra_type_contract")
        point = Point(3, 4)
        cfg = MappingProxyType({"k": "v"})
        ordered = OrderedDict([("a", 1), ("b", 2)])
        tags = TaggedList(["alpha", "beta"])
        nested_secret = MappingProxyType({"api_key": "sk-nested-extra"})

        adapter.info(
            "types intact",
            extra={
                "point": point,
                "cfg": cfg,
                "ordered": ordered,
                "tags": tags,
                "nested": nested_secret,
            },
        )

        rec = records_seen[-1]
        assert rec.point is point and isinstance(rec.point, Point)
        assert rec.cfg is cfg and isinstance(rec.cfg, MappingProxyType)
        assert rec.ordered is ordered and isinstance(rec.ordered, OrderedDict)
        assert rec.tags is tags and isinstance(rec.tags, TaggedList)
        assert rec.nested["api_key"] == "***REDACTED***"
        assert "sk-nested-extra" not in buf.getvalue()
        assert "Point(x=3, y=4)" in rendered_lines[-1]
    finally:
        stream_handler.close()
        capture.close()
        old_handlers, old_filters, old_level, old_propagate = saved
        host_logger.handlers = old_handlers
        host_logger.filters = old_filters
        host_logger.setLevel(old_level)
        host_logger.propagate = old_propagate


def test_plugin_logging_redacts_child_logger_own_handler_before_first_emit(isolated_log_dir):
    import io

    base_logger = logging.getLogger("N.E.K.O.Plugin_child_own_handler_r11")
    child_prop = logging.getLogger("N.E.K.O.Plugin_child_own_handler_r11.sub.prop")
    child_noprop = logging.getLogger("N.E.K.O.Plugin_child_own_handler_r11.sub.noprop")
    late_prop_name = "N.E.K.O.Plugin_child_own_handler_r11.late_only.prop"
    late_noprop_name = "N.E.K.O.Plugin_child_own_handler_r11.late_only.noprop"
    assert late_prop_name not in logging.Logger.manager.loggerDict
    assert late_noprop_name not in logging.Logger.manager.loggerDict

    saved_state = {
        lg: (list(lg.handlers), list(lg.filters), lg.level, lg.propagate)
        for lg in (base_logger, child_prop, child_noprop)
    }

    prop_buf = io.StringIO()
    prop_handler = logging.StreamHandler(prop_buf)
    prop_handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    noprop_buf = io.StringIO()
    noprop_handler = logging.StreamHandler(noprop_buf)
    noprop_handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    late_prop_buf = io.StringIO()
    late_prop_handler = logging.StreamHandler(late_prop_buf)
    late_prop_handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    late_noprop_buf = io.StringIO()
    late_noprop_handler = logging.StreamHandler(late_noprop_buf)
    late_noprop_handler.setFormatter(logging.Formatter("%(accessToken)s | %(message)s"))

    try:
        plogging.setup_plugin_logging("Plugin_child_own_handler_r11", own_root=False)

        late_prop = logging.getLogger(late_prop_name)
        late_noprop = logging.getLogger(late_noprop_name)
        saved_state[late_prop] = (
            list(late_prop.handlers),
            list(late_prop.filters),
            late_prop.level,
            late_prop.propagate,
        )
        saved_state[late_noprop] = (
            list(late_noprop.handlers),
            list(late_noprop.filters),
            late_noprop.level,
            late_noprop.propagate,
        )
        late_prop.handlers = [late_prop_handler]
        late_prop.setLevel(logging.INFO)
        late_prop.propagate = True

        late_noprop.handlers = [late_noprop_handler]
        late_noprop.setLevel(logging.INFO)
        late_noprop.propagate = False

        child_prop.handlers = [prop_handler]
        child_prop.setLevel(logging.INFO)
        child_prop.propagate = True

        child_noprop.handlers = [noprop_handler]
        child_noprop.setLevel(logging.INFO)
        child_noprop.propagate = False

        late_prop.info("hello late prop", extra={"accessToken": "tok-late-prop-secret"})
        late_noprop.info("hello late noprop", extra={"accessToken": "tok-late-noprop-secret"})
        child_prop.info("hello prop", extra={"accessToken": "tok-prop-child-secret"})
        child_noprop.info("hello noprop", extra={"accessToken": "tok-noprop-child-secret"})

        late_prop_out = late_prop_buf.getvalue()
        assert "tok-late-prop-secret" not in late_prop_out
        assert "***REDACTED*** | hello late prop" in late_prop_out

        late_noprop_out = late_noprop_buf.getvalue()
        assert "tok-late-noprop-secret" not in late_noprop_out
        assert "***REDACTED*** | hello late noprop" in late_noprop_out

        prop_out = prop_buf.getvalue()
        assert "tok-prop-child-secret" not in prop_out
        assert "***REDACTED*** | hello prop" in prop_out

        noprop_out = noprop_buf.getvalue()
        assert "tok-noprop-child-secret" not in noprop_out
        assert "***REDACTED*** | hello noprop" in noprop_out

        file_text = _read(isolated_log_dir / "plugin", "Plugin_child_own_handler_r11")
        assert "tok-late-prop-secret" not in file_text
        assert "tok-prop-child-secret" not in file_text
        assert "hello late prop" in file_text
        assert "hello prop" in file_text
    finally:
        prop_handler.close()
        noprop_handler.close()
        late_prop_handler.close()
        late_noprop_handler.close()
        for lg, (handlers, filters, level, propagate) in saved_state.items():
            saved_set = set(handlers)
            for attached in list(lg.handlers):
                if attached not in saved_set and getattr(attached, "_neko_owned", False):
                    attached.close()
            lg.handlers = handlers
            lg.filters = filters
            lg.setLevel(level)
            lg.propagate = propagate


@_POSIX_FORK
def test_plugin_logging_handler_wrap_lock_resets_across_fork(isolated_log_dir):
    import io
    import signal
    import threading
    import time

    acquired = threading.Event()
    release = threading.Event()

    def _hold_wrap_lock() -> None:
        with plogging._HANDLER_WRAP_LOCK:
            acquired.set()
            release.wait(timeout=10.0)

    holder = threading.Thread(target=_hold_wrap_lock, daemon=True)
    holder.start()
    assert acquired.wait(timeout=5.0)
    try:
        pid = os.fork()
        if pid == 0:
            try:
                buf = io.StringIO()
                child_handler = logging.StreamHandler(buf)
                child_handler.setFormatter(logging.Formatter("%(message)s"))
                child_logger = logging.getLogger("N.E.K.O.Plugin.fork_wrap_lock_contract")
                child_logger.handlers = [child_handler]
                child_logger.setLevel(logging.INFO)
                child_logger.propagate = False
                plogging.get_logger("fork_wrap_lock_contract").info(
                    "Authorization: Bearer fork-secret"
                )
                out = buf.getvalue()
                assert "Authorization=***REDACTED***" in out
                assert "fork-secret" not in out
                os._exit(0)
            except BaseException:
                os._exit(1)
    finally:
        release.set()
        holder.join(timeout=5.0)

    budget = WaitBudget(5.0)
    status = None
    while not budget.spent():
        waited_pid, wait_status = os.waitpid(pid, os.WNOHANG)
        if waited_pid == pid:
            status = wait_status
            break
        time.sleep(0.01)
    if status is None:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        pytest.fail("child deadlocked on inherited _HANDLER_WRAP_LOCK after fork")
    assert os.waitstatus_to_exitcode(status) == 0
