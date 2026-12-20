# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Robust logging configuration module
For exe-packaged applications, supporting:
- automatic selection of a suitable log directory (user data directory)
- log rotation (by size and time)
- automatic cleanup of old logs
- degradation strategy (fallbacks when writing is impossible)
- cross-platform support

╔══════════════════════════════════════════════════════════════════════════╗
║                        ⚠⚠⚠  WARNING  ⚠⚠⚠                                ║
║                                                                          ║
║   This module is the ONLY logging backend allowed in this repo. Every    ║
║   Python process (main_*, agent_*, memory_*, user_plugin_server, each    ║
║   Plugin subprocess) must go through setup_logging(service_name=...).    ║
║                                                                          ║
║   Strictly forbidden:                                                    ║
║     1. introducing third-party logging libs like loguru / structlog /    ║
║        logbook;                                                          ║
║     2. computing the log dir from cwd / __file__.parent (AppImage        ║
║        squashfs is read-only);                                           ║
║     3. creating your own FileHandler to bypass RobustLoggerConfig;       ║
║     4. writing plugin logs anywhere else.                                ║
║                                                                          ║
║   Whoever messes this up again will — in the maintainer's words — be     ║
║   killed.                                                                ║
║   Lint gate: scripts/check_no_loguru.py (CI: .github/workflows/          ║
║   analyze.yml).                                                          ║
╚══════════════════════════════════════════════════════════════════════════╝
"""
import os
import re
import stat
import sys
import logging
import threading
import urllib.parse
from collections.abc import Mapping
from logging.handlers import RotatingFileHandler as _StdlibRotatingFileHandler
from pathlib import Path
from datetime import datetime, timedelta

from config import APP_NAME

from utils.logging_layout import (
    NEKO_STORAGE_SELECTED_ROOT_ENV, documents_directory,
    get_selected_storage_root as _get_selected_storage_root_from_env,
    is_symlink_or_reparse_point as _is_symlink_or_reparse_point,
    log_directory_candidates, log_filename,
)



def _get_application_root() -> Path:
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            return Path(sys._MEIPASS)
        return Path(sys.executable).parent
    return Path(__file__).resolve().parents[1]


def _get_writable_application_directory() -> Path:
    """Return a writable path suitable as the base directory for log files."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return _get_application_root()


def _get_development_log_directory() -> Path:
    return _get_application_root() / "logs"


def mark_project_handler(handler):
    """Identify project-created sinks for explicit plugin child rebinding."""
    handler._neko_owned = True
    handler._neko_pid = os.getpid()


class _SafeStdStreamHandler(logging.StreamHandler):
    """StreamHandler bound to a standard stream that recovers if that stream is closed.

    When ``sys.stdout`` / ``sys.stderr`` is temporarily swapped and closed (for example,
    pytest ``capsys`` in an xdist worker), a long-lived ``StreamHandler`` would otherwise
    keep writing to the closed buffer and emit full ``Handler.handleError()`` tracebacks
    on every subsequent log record. Rebinding to the live standard stream only when the
    bound stream is closed avoids both closed-stream errors and redirecting logs into an
    unrelated capture while the previously bound stream is still open.
    """

    def __init__(self, stream_name: str = "stdout") -> None:
        if stream_name not in ("stdout", "stderr"):
            raise ValueError(f"Unsupported standard stream: {stream_name!r}")
        self._stream_name = stream_name
        logging.Handler.__init__(self)
        self.stream = getattr(sys, stream_name, None)

    @staticmethod
    def _is_open_stream(stream) -> bool:
        return stream is not None and getattr(stream, "closed", False) is not True

    def _resolve_open_stream(self):
        if self._is_open_stream(self.stream):
            return self.stream
        for candidate in (
            getattr(sys, self._stream_name, None),
            getattr(sys, f"__{self._stream_name}__", None),
        ):
            if self._is_open_stream(candidate):
                self.stream = candidate
                return candidate
        self.stream = None
        return None

    def flush(self) -> None:
        self.acquire()
        try:
            stream = self._resolve_open_stream()
            if stream is not None and hasattr(stream, "flush"):
                stream.flush()
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            stream = self._resolve_open_stream()
            if stream is None:
                return
            msg = self.format(record)
            stream.write(msg + self.terminator)
            self.flush()
        except RecursionError:
            raise
        except Exception:
            self.handleError(record)


def create_console_stream_handler(stream_name: str = "stdout") -> logging.StreamHandler:
    """Create a console StreamHandler that recovers if its captured std stream is closed."""
    return _SafeStdStreamHandler(stream_name)


def _assert_safe_log_file_target(path: str | os.PathLike[str], allowed_root: Path) -> Path:
    """Validate that allowed_root is a real directory and target is a safe non-symlink path inside it."""
    root = Path(allowed_root)
    if _is_symlink_or_reparse_point(root):
        raise OSError(f"Refusing symlink/reparse allowed log root: {root}")
    st_root = os.lstat(os.fspath(root))
    if not stat.S_ISDIR(st_root.st_mode):
        raise OSError(f"Allowed log root is not a directory: {root}")
    target = Path(path)
    if _is_symlink_or_reparse_point(target):
        raise OSError(f"Refusing symlink/reparse log target: {target}")
    root_real = os.path.normcase(os.path.realpath(str(root)))
    parent_real = os.path.normcase(os.path.realpath(str(target.parent)))
    if os.path.commonpath([root_real, parent_real]) != root_real:
        raise ValueError(f"Log directory escapes allowed root: {target.parent}")
    target_real = os.path.normcase(os.path.realpath(str(target)))
    if os.path.commonpath([root_real, target_real]) != root_real or target_real == root_real:
        raise ValueError(f"Log target escapes allowed root: {target}")
    return target


def _assert_existing_regular_log_file(path: str | os.PathLike[str]) -> None:
    """Allow absent log slots and regular files; reject special files such as FIFOs or directories."""
    try:
        st = os.lstat(os.fspath(path))
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"Refusing non-regular log rotation target: {path}")


def _open_log_file_nofollow(
    path: str | os.PathLike[str],
    mode: str,
    encoding: str | None,
    errors: str | None,
    allowed_root: Path,
):
    """Open a regular log file within allowed_root without following symlinks or reparse points."""
    target = _assert_safe_log_file_target(path, allowed_root)
    base_mode = mode.replace("b", "").replace("t", "")
    if base_mode == "a":
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    elif base_mode == "a+":
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
    elif base_mode == "w":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    elif base_mode == "w+":
        flags = os.O_RDWR | os.O_CREAT | os.O_TRUNC
    else:
        raise ValueError(f"Unsupported log file mode: {mode!r}")

    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)

    def _opener(file_path: str, _default_flags: int) -> int:
        fd = os.open(file_path, flags, 0o666)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"Refusing non-regular log target: {target}")
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        return fd

    return open(os.fspath(target), mode, encoding=encoding, errors=errors, opener=_opener)


class _SafeRotatingFileHandler(_StdlibRotatingFileHandler):
    """RotatingFileHandler that rejects symlinks/reparse points and root escapes on open."""

    def __init__(
        self,
        filename,
        allowed_root: Path | None = None,
        mode: str = "a",
        maxBytes: int = 0,
        backupCount: int = 0,
        encoding: str | None = None,
        delay: bool = False,
        errors: str | None = None,
    ):
        """Initialize the handler after validating the initial target path and allowed root."""
        root = Path(allowed_root) if allowed_root is not None else Path(filename).parent
        self._bind_allowed_root(root)
        _assert_safe_log_file_target(filename, self._allowed_root)
        super().__init__(
            filename,
            mode=mode,
            maxBytes=maxBytes,
            backupCount=backupCount,
            encoding=encoding,
            delay=delay,
            errors=errors,
        )

    def _bind_allowed_root(self, allowed_root: Path) -> None:
        """Bind and fail-closed verify allowed_root directory before opening or rotating logs."""
        root = Path(os.path.abspath(os.fspath(allowed_root)))
        if _is_symlink_or_reparse_point(root):
            raise OSError(f"Refusing symlink/reparse allowed log root: {root}")
        st = os.lstat(os.fspath(root))
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(f"Allowed log root is not a directory: {root}")
        self._allowed_root = root
        self._allowed_root_real = os.path.normcase(os.path.realpath(os.fspath(root)))
        self._allowed_root_identity = (
            (int(st.st_dev), int(st.st_ino)) if getattr(st, "st_ino", 0) else None
        )

    def _assert_allowed_root_unchanged(self) -> None:
        """Ensure allowed_root remains a real directory at the same canonical path."""
        if _is_symlink_or_reparse_point(self._allowed_root):
            raise OSError(f"Refusing symlink/reparse allowed log root: {self._allowed_root}")
        st = os.lstat(os.fspath(self._allowed_root))
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(f"Allowed log root is not a directory: {self._allowed_root}")
        current_real = os.path.normcase(os.path.realpath(os.fspath(self._allowed_root)))
        if current_real != self._allowed_root_real:
            raise OSError(f"Allowed log root resolved path changed: {self._allowed_root}")
        current_identity = (
            (int(st.st_dev), int(st.st_ino)) if getattr(st, "st_ino", 0) else None
        )
        if current_identity != self._allowed_root_identity:
            self._allowed_root_identity = current_identity

    def _open(self):
        """Open the active log file without following symlinks."""
        self._assert_allowed_root_unchanged()
        return _open_log_file_nofollow(
            self.baseFilename,
            self.mode,
            self.encoding,
            self.errors,
            self._allowed_root,
        )

    def doRollover(self):
        """Validate root identity and rotation targets before performing rollover."""
        self._assert_allowed_root_unchanged()
        _assert_safe_log_file_target(self.baseFilename, self._allowed_root)
        _assert_existing_regular_log_file(self.baseFilename)
        for idx in range(1, self.backupCount + 1):
            rotated = self.rotation_filename(f"{self.baseFilename}.{idx}")
            _assert_safe_log_file_target(rotated, self._allowed_root)
            _assert_existing_regular_log_file(rotated)
        return super().doRollover()


# Keep module-level RotatingFileHandler exported for tests that monkeypatch it
# (e.g. plugin/tests/integration/test_logging_compatibility.py).
RotatingFileHandler = _SafeRotatingFileHandler


def _create_rotating_file_handler(
    filename,
    *,
    allowed_root: Path,
    maxBytes: int,
    backupCount: int,
    encoding: str,
    delay: bool,
):
    """Instantiate a rotating file handler via RotatingFileHandler with safe containment checks."""
    _assert_safe_log_file_target(filename, allowed_root)
    if RotatingFileHandler is _SafeRotatingFileHandler:
        return RotatingFileHandler(
            filename,
            allowed_root=allowed_root,
            maxBytes=maxBytes,
            backupCount=backupCount,
            encoding=encoding,
            delay=delay,
        )
    handler = RotatingFileHandler(
        filename,
        maxBytes=maxBytes,
        backupCount=backupCount,
        encoding=encoding,
        delay=delay,
    )
    if isinstance(handler, _SafeRotatingFileHandler):
        handler._bind_allowed_root(allowed_root)
    return handler


def format_log_message(message, args):
    """One interpolation policy for SDK records and ordinary stdlib records."""
    text = str(message)
    if not args:
        return text
    # Match LogRecord's normalization when an adapter passes one mapping.
    if isinstance(args, tuple) and len(args) == 1 and isinstance(args[0], Mapping) and args[0]:
        args = args[0]
    braces = "{" in text and "}" in text
    legacy_braces = braces and "%" not in text
    if not legacy_braces:
        try:
            return text % args
        except (TypeError, ValueError):
            if not braces:
                raise
    try:
        if isinstance(args, Mapping):
            try:
                return text.format(**args)
            except IndexError:
                return text.format(args)
        return text.format(*(args if isinstance(args, tuple) else (args,)))
    except Exception:
        return f"{text} | args={args!r}"


def install_message_formatting() -> None:
    if getattr(logging, "_neko_brace_compat_installed", False):
        return

    original_get_message = logging.LogRecord.getMessage

    def _compat_get_message(record: logging.LogRecord) -> str:
        try:
            return original_get_message(record)
        except TypeError:
            msg = str(record.msg)
            args = record.args
            if not args or "%" in msg or "{" not in msg or "}" not in msg:
                raise
            try:
                if isinstance(args, dict):
                    return msg.format(**args)
                if not isinstance(args, tuple):
                    args = (args,)
                return msg.format(*args)
            except Exception:
                return f"{msg} | args={record.args!r}"

    logging.LogRecord.getMessage = _compat_get_message
    logging._neko_brace_compat_installed = True


_LOG_CONTROL_CHARACTER_ESCAPES = str.maketrans({
    code: f"\\x{code:02x}"
    for code in (*range(32), *range(127, 160))
    if code not in (9, 10)
})


class _SafeLogFormatter(logging.Formatter):
    """Escape terminal controls after formatting messages, metadata and tracebacks.

    Keep newlines and tabs for existing multiline logs and traceback indentation.
    Escaping the final output also covers exception/stack text without replacing
    the original message or arguments shared by other handlers.
    """

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).translate(_LOG_CONTROL_CHARACTER_ESCAPES)


def create_log_formatter():
    """Use the shared output format and terminal-control escaping for every sink."""
    return _SafeLogFormatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s',
                             '%Y-%m-%d %H:%M:%S')


class RobustLoggerConfig:
    """Robust logging configuration class"""
    
    # Default configuration.
    DEFAULT_LOG_LEVEL = logging.INFO
    DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10MB per log file
    DEFAULT_BACKUP_COUNT = 5  # Keep 5 backup files
    DEFAULT_LOG_RETENTION_DAYS = 30  # Keep logs for 30 days
    
    def __init__(self, app_name=None, service_name=None, log_level=None, max_bytes=None,
                 backup_count=None, retention_days=None, log_subdir=None):
        """
        Initialize logging configuration

        Args:
            app_name: application name, used to create the log directory; defaults to APP_NAME from config
            service_name: service name, distinguishing log files of different services (e.g. Main, Memory, Agent)
            log_level: log level
            max_bytes: maximum size of a single log file
            backup_count: number of backup files to keep
            retention_days: days to keep logs
            log_subdir: which subdirectory under the base dir logs land in (e.g. "plugin").
                Default None = write directly to the base dir ``<docs>/N.E.K.O/logs/``.
                Passing ``"plugin"`` routes logs to ``<docs>/N.E.K.O/logs/plugin/``, used
                to tuck the many plugin subprocess logs out of the top level into one
                subdirectory, keeping them apart from host-process logs like
                PluginServer / Main / Memory / Agent.
        """
        from utils.logging_layout import _validate_log_name_component

        self.app_name = app_name if app_name is not None else APP_NAME
        _validate_log_name_component(self.app_name, label="app_name")
        self.service_name = service_name  # Service name distinguishes filenames.
        _validate_log_name_component(self.service_name, label="service_name")
        self.log_level = log_level or self.DEFAULT_LOG_LEVEL
        self.max_bytes = max_bytes or self.DEFAULT_MAX_BYTES
        self.backup_count = backup_count or self.DEFAULT_BACKUP_COUNT
        self.retention_days = retention_days or self.DEFAULT_LOG_RETENTION_DAYS
        self.log_subdir = log_subdir

        # Get the base log directory, then route to the log_subdir subdirectory.
        self.log_dir = self._get_log_directory()
        self._log_root = self.log_dir
        root_is_link = _is_symlink_or_reparse_point(self._log_root)
        if log_subdir is not None:
            raw_subdir = str(log_subdir)
            if "\x00" in raw_subdir:
                raise ValueError("log_subdir must not contain NUL bytes")
            safe = raw_subdir.strip().strip("/\\")
            if safe:
                if os.path.splitdrive(safe)[0] or ":" in safe:
                    raise ValueError(f"log_subdir must not contain a drive prefix: {log_subdir!r}")
                parts = safe.replace("\\", "/").split("/")
                if any(part in ("", ".", "..") for part in parts):
                    raise ValueError(f"log_subdir must not contain traversal segments: {log_subdir!r}")
                candidate_dir = self.log_dir.joinpath(*parts)
                if not root_is_link:
                    prefix = self._log_root
                    for part in parts:
                        prefix = prefix / part
                        if _is_symlink_or_reparse_point(prefix):
                            raise ValueError(f"log_subdir must not traverse symlinks: {log_subdir!r}")
                    log_root_real = os.path.normcase(os.path.realpath(str(self._log_root)))
                    candidate_real = os.path.normcase(os.path.realpath(str(candidate_dir)))
                    if os.path.commonpath([log_root_real, candidate_real]) != log_root_real or candidate_real == log_root_real:
                        raise ValueError(f"log_subdir escapes log root: {log_subdir!r}")
                self.log_dir = candidate_dir

        # Log filename includes service_name when present; otherwise use only app_name.
        self.log_file = self.log_dir / log_filename(self.service_name, app_name=self.app_name)
        
        if not root_is_link:
            # Ensure the log directory exists.
            self._ensure_log_directory()
            
            # Clean up old logs.
            self._cleanup_old_logs()
    
    def _get_log_directory(self):
        """Probe the shared candidates in the historical fallback order."""
        candidates = log_directory_candidates(
            self.app_name, documents=self._get_documents_directory,
            application=_get_writable_application_directory,
            selected_root=_get_selected_storage_root_from_env,
        )
        for directory in candidates:
            try:
                if self._test_directory_writable(directory):
                    return directory
            except Exception as error:
                print(f"Warning: Failed to use log directory {directory}: {error}", file=sys.stderr)
        print("Warning: All log directory attempts failed, using application directory", file=sys.stderr)
        return _get_writable_application_directory() / "logs"

    def _get_documents_directory(self):
        return documents_directory()

    @staticmethod
    def _create_directory_incrementally(directory: Path) -> None:
        """Create missing ancestor directories incrementally, stopping at self-parent roots."""
        dirs_to_create = []
        current = directory
        while current and not current.exists():
            dirs_to_create.append(current)
            parent = current.parent
            if parent == current:
                raise FileNotFoundError(f"Root directory does not exist: {current}")
            current = parent
        for dir_path in reversed(dirs_to_create):
            if not dir_path.exists():
                dir_path.mkdir(exist_ok=True)

    def _test_directory_writable(self, directory):
        """
        Test whether a directory is writable
        
        Args:
            directory: directory to test
            
        Returns:
            bool: whether it is writable
        """
        try:
            if _is_symlink_or_reparse_point(directory):
                return False
            RobustLoggerConfig._create_directory_incrementally(directory)
            if _is_symlink_or_reparse_point(directory):
                return False
            
            # Try creating a test file. The name is per process and thread: plugin
            # processes start concurrently against one log directory, and with a
            # shared name one probe's unlink races another's write. The loser
            # read the directory as unwritable and fell back to the next
            # candidate (Documents/N.E.K.O/logs), even with a selected root set.
            test_file = directory / f".write_test.{os.getpid()}.{threading.get_ident()}"
            test_file.write_text("test", encoding="utf-8")
            test_file.unlink()
            return True
        except Exception:
            return False
    
    def _ensure_log_directory(self):
        """Ensure the log directory exists"""
        try:
            log_root = getattr(self, "_log_root", None)
            if (log_root is not None and _is_symlink_or_reparse_point(log_root)) or _is_symlink_or_reparse_point(self.log_dir):
                return
            RobustLoggerConfig._create_directory_incrementally(self.log_dir)
        except Exception as e:
            print(f"Error: Failed to create log directory: {e}", file=sys.stderr)
            raise
    
    def _cleanup_old_logs(self):
        """Clean up old log files past the retention period.

        Besides the main log directory, source-mode runs also sweep the dev DEBUG
        directory (``<repo>/logs/``), so daily-rolled ``*_debug_YYYYMMDD.log`` files
        don't pile up forever.
        """
        log_root = getattr(self, "_log_root", None)
        if log_root is not None and _is_symlink_or_reparse_point(log_root):
            return
        cutoff_date = datetime.now() - timedelta(days=self.retention_days)
        dirs_to_scan = [self.log_dir]
        if not getattr(sys, "frozen", False):
            try:
                dev_dir = _get_development_log_directory()
                if dev_dir.exists() and dev_dir.resolve() != self.log_dir.resolve():
                    dirs_to_scan.append(dev_dir)
            except Exception as e:
                print(f"Warning: Failed to resolve dev debug dir for cleanup: {e}", file=sys.stderr)

        for scan_dir in dirs_to_scan:
            try:
                if _is_symlink_or_reparse_point(scan_dir):
                    continue
                for log_file in scan_dir.glob(f"{self.app_name}_*.log*"):
                    try:
                        file_mtime = datetime.fromtimestamp(log_file.stat().st_mtime)
                        if file_mtime < cutoff_date:
                            log_file.unlink()
                            print(f"Cleaned up old log file: {log_file.name}")
                    except Exception as e:
                        print(f"Warning: Failed to clean up log file {log_file}: {e}", file=sys.stderr)
            except Exception as e:
                print(f"Warning: Failed to cleanup old logs in {scan_dir}: {e}", file=sys.stderr)
    
    def _resolve_console_level(self) -> int:
        """Decide the console handler's level.

        Default: max(log_level, INFO) — even with DEBUG enabled overall, the console
        only shows INFO+; DEBUG goes to files. Override with NEKO_LOG_CONSOLE_LEVEL=DEBUG/INFO/...
        """
        override = (os.environ.get("NEKO_LOG_CONSOLE_LEVEL") or "").strip().upper()
        if override:
            level = logging.getLevelName(override)
            if isinstance(level, int):
                return level
        return max(self.log_level, logging.INFO)

    def get_log_file_path(self):
        """Get the log file path"""
        return str(self.log_file)
    
    def get_log_directory_path(self):
        """Get the log directory path"""
        return str(self.log_dir)
    
    def setup_logger(self, logger_name=None):
        """Configure a host logger with the upstream replacement semantics."""
        logger_name = logger_name or (f"{self.app_name}.{self.service_name}" if self.service_name else self.app_name)
        logger = logging.getLogger(logger_name)
        logger.setLevel(self.log_level)
        logger.propagate = False
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
        for handler in self.iter_handlers():
            try:
                logger.addHandler(handler)
            except Exception as error:
                handler.close()
                print(f"Warning: Failed to add log handler: {error}", file=sys.stderr)
        return logger

    def iter_handlers(self, *, delay=False):
        """Construct backend sinks without installing or replacing logger bindings.

        The host installs each sink as before. Plugins may build a complete set
        with delayed file opens before committing their own configuration.
        """
        # Log format.
        formatter = create_log_formatter()
        
        # Console defaults to INFO: DEBUG floods terminals instantly; disk logging suffices.
        # Set NEKO_LOG_CONSOLE_LEVEL=DEBUG for rare local troubleshooting requiring console DEBUG.
        console_level = self._resolve_console_level()

        # 1. Console handler.
        try:
            console_handler = create_console_stream_handler("stdout")
            console_handler.setLevel(console_level)
            console_handler.setFormatter(formatter)
            mark_project_handler(console_handler)
            yield console_handler
        except Exception as e:
            print(f"Warning: Failed to add console handler: {e}", file=sys.stderr)
        
        # 2. Rotating file handler.
        try:
            # Use _SafeRotatingFileHandler for size-based rotation without following symlinks.
            # Probe now, but open the live stream on first emit. A previous
            # writer may rotate the file while replacements are being built.
            if delay:
                with _open_log_file_nofollow(
                    self.log_file, "a", encoding="utf-8", errors=None, allowed_root=self._log_root
                ):
                    pass
            file_handler = _create_rotating_file_handler(
                self.log_file,
                allowed_root=self._log_root,
                maxBytes=self.max_bytes,
                backupCount=self.backup_count,
                encoding='utf-8',
                delay=delay,
            )
            # Main log accepts INFO+; DEBUG goes to a separate dev file to keep the unified user log clean.
            file_handler.setLevel(max(self.log_level, logging.INFO))
            file_handler.setFormatter(formatter)
            mark_project_handler(file_handler)
            file_handler._neko_log_root = self._log_root.absolute()
            yield file_handler
        except Exception as e:
            print(f"Error: Failed to add file handler: {e}", file=sys.stderr)
            # File-handler failures must not stop the application.

        # 2b. Dev-only DEBUG handler: enable only for source runs, writing under source logs/,
        # accepting only DEBUG (INFO+ already goes to the main log). Do not attach when frozen:
        # AppImage squashfs is read-only, and packaged users do not need developer debug logs.
        if not getattr(sys, "frozen", False) and self.log_level <= logging.DEBUG:
            try:
                dev_debug_dir = _get_development_log_directory()
                dev_debug_dir.mkdir(parents=True, exist_ok=True)
                debug_filename = log_filename(self.service_name, app_name=self.app_name, kind="debug")
                debug_handler = _create_rotating_file_handler(
                    dev_debug_dir / debug_filename,
                    allowed_root=dev_debug_dir,
                    maxBytes=self.max_bytes,
                    backupCount=self.backup_count,
                    encoding='utf-8',
                    delay=True,
                )
                debug_handler.setLevel(logging.DEBUG)
                debug_handler.addFilter(lambda r: r.levelno < logging.INFO)
                debug_handler.setFormatter(formatter)
                mark_project_handler(debug_handler)
                yield debug_handler
            except Exception as e:
                print(f"Warning: Failed to add dev debug handler: {e}", file=sys.stderr)

        # 3. Error-log handler (separate ERROR-and-above output).
        try:
            error_filename = log_filename(self.service_name, app_name=self.app_name, kind="error")
            error_log_file = self.log_dir / error_filename
            if delay:
                with _open_log_file_nofollow(
                    error_log_file, "a", encoding="utf-8", errors=None, allowed_root=self._log_root
                ):
                    pass
            error_handler = _create_rotating_file_handler(
                error_log_file,
                allowed_root=self._log_root,
                maxBytes=self.max_bytes,
                backupCount=self.backup_count,
                encoding='utf-8',
                delay=delay,
            )
            error_handler.setLevel(logging.ERROR)
            error_handler.setFormatter(formatter)
            mark_project_handler(error_handler)
            yield error_handler
        except Exception as e:
            print(f"Warning: Failed to add error handler: {e}", file=sys.stderr)
        


class EnhancedLogger:
    """Enhanced logger wrapper that handles tracebacks automatically"""
    
    def __init__(self, logger):
        self._logger = logger
    
    def __getattr__(self, name):
        """Proxy all other methods to the original logger"""
        return getattr(self._logger, name)
    
    def error(self, msg, *args, exc_info=None, **kwargs):
        """
        Enhanced error method that automatically includes the traceback
        
        Args:
            msg: error message
            exc_info: whether to include exception info, default True (auto-detect)
            *args, **kwargs: other arguments passed through to the original logger.error
        """
        # In exception context, automatically set exc_info=True unless explicitly supplied.
        if exc_info is None:
            import sys
            exc_info = sys.exc_info()[0] is not None
        
        self._logger.error(msg, *args, exc_info=exc_info, **kwargs)
    
    def exception(self, msg, *args, **kwargs):
        """Exception logging method (always includes the traceback)"""
        self._logger.exception(msg, *args, **kwargs)


def setup_logging(app_name=None, service_name=None, log_level=None, silent=False,
                  log_subdir=None):
    """
    Convenience function: set up logging configuration

    Args:
        app_name: application name, defaults to APP_NAME from config (determines the log directory)
        service_name: service name, distinguishing log files of different services (e.g. Main, Memory, Agent)
        log_level: log level
        silent: silent mode, no init message printed (for subprocesses, avoiding duplicate output)
        log_subdir: log subdirectory. Plugin subprocesses pass ``"plugin"`` to tuck
            ``N.E.K.O_Plugin_<id>_*.log`` under ``logs/plugin/``, keeping them apart
            from host-process logs like PluginServer / Main / Memory / Agent.
            Default ``None`` = keep the old behavior, writing to the ``logs/`` base directory.

    Returns:
        tuple: (enhanced logger instance, logging config object)

    Note:
        The returned logger automatically includes the traceback on error() calls (when in an exception context)
        logger.exception() can also be used to record exception info explicitly
    """
    config = RobustLoggerConfig(
        app_name=app_name,
        service_name=service_name,
        log_level=log_level,
        log_subdir=log_subdir,
    )
    # Use namespaced logger names (e.g. N.E.K.O.Agent)
    # to avoid collisions with third-party loggers (a library may well have an "Agent" logger of its own).
    base_logger = config.setup_logger()
    
    # Attach handlers to the APP_NAME parent logger so cross-service shared modules (utils, config, etc.)
    # also write to files. Shared modules use get_module_logger(__name__) for loggers such as
    # N.E.K.O.utils.xxx, whose propagation reaches this parent and is captured.
    _ensure_shared_parent_logger(config, base_logger)

    # Wrap as an enhanced logger.
    logger = EnhancedLogger(base_logger)
    
    # Record logging configuration (skip in subprocess silent mode).
    if not silent:
        service_info = f"{service_name}" if service_name else config.app_name
        logger.info(f"=== {service_info} 日志系统已初始化 ===")
        logger.info(f"日志目录: {config.get_log_directory_path()}")
        logger.info(f"日志级别: {logging.getLevelName(config.log_level)}")
        logger.info("=" * 50)
    
    return logger, config


# =============================================================================
# Unified rate-limiting log filter.
# =============================================================================

# A single quote is a legal URL path character, so it must not end the match:
# stopping there would leave the query (and any token in it) unredacted.
_HTTP_REQUEST_URL_RE = re.compile(r'https?://[^\s"<>]+', re.IGNORECASE)


def _redact_httpx_url(raw_url: object) -> str:
    """Strip userinfo and redact all query parameter values from a logged URL."""
    url_str = str(raw_url)
    if "@" not in url_str and "?" not in url_str and "#" not in url_str:
        return url_str
    try:
        parts = urllib.parse.urlsplit(url_str)
    except ValueError:
        return "<redacted-url>"
    netloc = parts.netloc
    if "@" in netloc:
        _, host_part = netloc.rsplit("@", 1)
        netloc = f"***@{host_part}"
    query = parts.query
    if query:
        redacted_segments = []
        for segment in query.split("&"):
            if not segment:
                redacted_segments.append("")
            elif "=" in segment:
                key, _ = segment.split("=", 1)
                redacted_segments.append(f"{key}=***")
            else:
                # A valueless segment may itself be a bare token (e.g. ?SECRET).
                redacted_segments.append("***")
        query = "&".join(redacted_segments)
    fragment = "***" if parts.fragment else ""
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


class RateLimitedEndpointFilter(logging.Filter):
    """
    Unified rate-limited log filter
    
    Three modes are supported:
    1. full suppression: logs for certain endpoints are never shown
    2. success-only suppression: logs for certain endpoints are hidden only when
       the record carries a 2xx status code (httpx client logs)
    3. rate limiting: logs for certain endpoints are shown only once every N seconds

    Usage example:
        filter = RateLimitedEndpointFilter(
            suppressed_endpoints=["/health", "/ping"],
            rate_limited_endpoints=["/api/tasks", "/status"],
            rate_limit_interval=15.0
        )
        logging.getLogger("uvicorn.access").addFilter(filter)
    """

    DEFAULT_RATE_LIMIT_INTERVAL = 15.0  # Default: 15 seconds.

    def __init__(self,
                 suppressed_endpoints: list = None,
                 rate_limited_endpoints: list = None,
                 rate_limit_interval: float = None,
                 rate_limit_message: str = None,
                 suppressed_on_success_endpoints: list = None,
                 redact_request_urls: bool = False):
        """
        Initialize the filter

        Args:
            suppressed_endpoints: endpoints to suppress entirely (logs never shown)
            rate_limited_endpoints: endpoints to rate-limit (shown once every N seconds)
            rate_limit_interval: rate-limit interval in seconds, default 15
            rate_limit_message: rate-limit hint message, default "(this log is shown every {N} seconds)"
            suppressed_on_success_endpoints: endpoints whose logs are hidden only
                when the record's status code is 2xx; other statuses, or records
                without a readable status code, are still shown
            redact_request_urls: when True, strip userinfo and redact query values
                from ``HTTP Request:`` records before they are emitted (applied
                after endpoint matching so query-bearing suppression patterns keep
                working)
        """
        super().__init__()
        self.suppressed_endpoints = suppressed_endpoints or []
        self.suppressed_on_success_endpoints = suppressed_on_success_endpoints or []
        self.rate_limited_endpoints = rate_limited_endpoints or []
        self.rate_limit_interval = rate_limit_interval or self.DEFAULT_RATE_LIMIT_INTERVAL
        self.rate_limit_message = rate_limit_message or f"(此日志每{int(self.rate_limit_interval)}秒显示一次)"
        self.redact_request_urls = bool(redact_request_urls)
        
        # Track each endpoint's previous log time.
        self._last_log_times = {}
    
    def filter(self, record: logging.LogRecord) -> bool:
        """
        Filter a log record
        
        Returns:
            bool: True to show the log, False to suppress it
        """
        import time
        
        # Always display WARNING and ERROR logs.
        if record.levelno > logging.INFO:
            if self.redact_request_urls:
                self._redact_request_url(record)
            return True
        
        msg = record.getMessage()
        
        # Check fully suppressed endpoints.
        for endpoint in self.suppressed_endpoints:
            if endpoint in msg:
                return False

        # Check success-only suppressed endpoints.
        if self.suppressed_on_success_endpoints and self._is_success_status(record):
            for endpoint in self.suppressed_on_success_endpoints:
                if endpoint in msg:
                    return False

        # Check rate-limited endpoints.
        current_time = time.time()
        for endpoint in self.rate_limited_endpoints:
            if endpoint in msg:
                last_time = self._last_log_times.get(endpoint, 0)
                if current_time - last_time >= self.rate_limit_interval:
                    self._last_log_times[endpoint] = current_time
                    if self.redact_request_urls:
                        self._redact_request_url(record)
                    # Add a rate-limit notice.
                    record.msg = f"{record.msg} {self.rate_limit_message}"
                    return True
                else:
                    return False
        
        if self.redact_request_urls:
            self._redact_request_url(record)
        return True

    @staticmethod
    def _redact_request_url(record: logging.LogRecord) -> None:
        """Redact userinfo and query values from httpx ``HTTP Request:`` records."""
        msg = record.msg
        if not isinstance(msg, str) or not msg.startswith("HTTP Request:"):
            return
        args = record.args
        if isinstance(args, tuple) and len(args) >= 2:
            record.args = (args[0], _redact_httpx_url(args[1]), *args[2:])
        elif not args:
            record.msg = _HTTP_REQUEST_URL_RE.sub(
                lambda match: _redact_httpx_url(match.group(0)), msg
            )

    @staticmethod
    def _is_success_status(record: logging.LogRecord) -> bool:
        """Return True only when the record carries a 2xx status code.

        httpx logs ``'HTTP Request: %s %s "%s %d %s"'`` with args
        ``(method, url, http_version, status_code, reason_phrase)``. Any other
        shape counts as "unknown" and is never treated as success.
        """
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return False
        status_code = args[3]
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            return False
        return 200 <= status_code < 300

    def reset_timer(self, endpoint: str = None):
        """
        Reset timers
        
        Args:
            endpoint: endpoint to reset; resets all when None
        """
        if endpoint:
            self._last_log_times.pop(endpoint, None)
        else:
            self._last_log_times.clear()


class ThrottledLogger:
    """
    Rate-limited logger wrapper
    
    For business-logic scenarios that need rate-limited logging
    
    Usage example:
        throttled = ThrottledLogger(logger, interval=15.0)
        throttled.info("mcp_check", "MCP availability check result: ready")  # logged once every 15s
    """
    
    def __init__(self, logger, interval: float = 15.0):
        """
        Initialize the rate-limited logger
        
        Args:
            logger: original logger instance
            interval: rate-limit interval in seconds
        """
        self._logger = logger
        self._interval = interval
        self._last_log_times = {}
    
    def _should_log(self, key: str) -> bool:
        """Check whether the log should be recorded"""
        import time
        current_time = time.time()
        last_time = self._last_log_times.get(key, 0)
        if current_time - last_time >= self._interval:
            self._last_log_times[key] = current_time
            return True
        return False
    
    def _format_message(self, msg: str) -> str:
        """Format the message, appending the rate-limit hint"""
        return f"{msg} (此日志每{int(self._interval)}秒显示一次)"
    
    def debug(self, key: str, msg: str, *args, **kwargs):
        """Rate-limited debug log"""
        if self._should_log(key):
            self._logger.debug(self._format_message(msg), *args, **kwargs)
    
    def info(self, key: str, msg: str, *args, **kwargs):
        """Rate-limited info log"""
        if self._should_log(key):
            self._logger.info(self._format_message(msg), *args, **kwargs)
    
    def warning(self, key: str, msg: str, *args, **kwargs):
        """Rate-limited warning log"""
        if self._should_log(key):
            self._logger.warning(self._format_message(msg), *args, **kwargs)
    
    def error(self, key: str, msg: str, *args, **kwargs):
        """Rate-limited error log"""
        if self._should_log(key):
            self._logger.error(self._format_message(msg), *args, **kwargs)
    
    def reset(self, key: str = None):
        """Reset timers"""
        if key:
            self._last_log_times.pop(key, None)
        else:
            self._last_log_times.clear()


# =============================================================================
# Predefined filter configurations.
# =============================================================================

# Main Server endpoint configuration.
MAIN_SERVER_SUPPRESSED_ENDPOINTS = [
    "/api/characters/current_catgirl",
    "/api/agent/computer_use/availability",
    "/api/agent/mcp/availability",
    "/api/steam/update-playtime",
    # Active appearance renderers poll the current palette from each window.
    "/api/appearance/theme.json",
    # OAuth callbacks carry short-lived code/state in the query string.  The
    # route handles them, but the raw request target must never reach access logs.
    "/oauth/callback",
    "/api/card-drop/oauth/callback",
    "/api/card-drop/steam-callback",
]

MAIN_SERVER_RATE_LIMITED_ENDPOINTS = [
]

# Agent Server endpoint configuration.
AGENT_SERVER_SUPPRESSED_ENDPOINTS = [
    "/computer_use/availability",
    "/mcp/availability",
]

AGENT_SERVER_RATE_LIMITED_ENDPOINTS = [
    "/tasks",
]

# HTTPX client suppression configuration.
HTTPX_SUPPRESSED_PATTERNS = [
    "/computer_use/availability",
    "/mcp/availability",
    # Crawler domains — music (music_crawlers.py)
    "music.163.com",
    "soundcloud.com",
    "itunes.apple.com",
    "musopen.org",
    "freemusicarchive.org",
    "bandcamp.com",
    # Crawler domains — memes (meme_fetcher.py)
    "imgflip.com",
    # 2026-04-16: doutub.com changed ownership and hosts illicit services; disable it.
    # "doutub.com",
    "fabiaoqing.com",
    "doutupk.com",
    # Crawler domains — web scraper (web_scraper.py)
    "bilibili.com",
    "reddit.com",
    "weibo.com",
    "weibo.cn",
    "twitter.com",
    "google.com/search",
    "baidu.com",
    "douyin.com",
    "kuaishou.com",
    "trends24.in",
    "getdaytrends.com",
]

# HTTPX client: hide only 2xx responses; failures still reach the log so an
# unreachable or erroring peer stays visible.
HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS = [
    # Main Server -> Memory Server knowledge availability heartbeat (every 60s).
    "/internal/knowledge/availability",
    # Plugin Server -> Market update check; market_bridge logs its own
    # "[market-update-check]" line with the status, so the httpx line is a duplicate.
    "/api/v1/plugins/latest-versions",
    # Main Server -> community: visit-hub poll (every ~5s) plus the bearer identity
    # check in front of it. "/api/users/me" also covers "/api/users/me/presence".
    "/api/users/me",
    "/following?limit=",
    "/api/notifications?unread=true",
]

# HTTPX client rate limits (display once every N seconds).
HTTPX_RATE_LIMITED_PATTERNS = [
    "/mcp",  # Rate-limit MCP request logs.
    "/tasks",  # Rate-limit task-status polling requests.
]


def create_main_server_filter() -> RateLimitedEndpointFilter:
    """Create the Main Server log filter"""
    return RateLimitedEndpointFilter(
        suppressed_endpoints=MAIN_SERVER_SUPPRESSED_ENDPOINTS,
        rate_limited_endpoints=MAIN_SERVER_RATE_LIMITED_ENDPOINTS,
        rate_limit_interval=15.0
    )


def create_agent_server_filter() -> RateLimitedEndpointFilter:
    """Create the Agent Server log filter"""
    return RateLimitedEndpointFilter(
        suppressed_endpoints=AGENT_SERVER_SUPPRESSED_ENDPOINTS,
        rate_limited_endpoints=AGENT_SERVER_RATE_LIMITED_ENDPOINTS,
        rate_limit_interval=15.0
    )


def create_httpx_filter() -> RateLimitedEndpointFilter:
    """Create the HTTPX client log filter"""
    return RateLimitedEndpointFilter(
        suppressed_endpoints=HTTPX_SUPPRESSED_PATTERNS,
        suppressed_on_success_endpoints=HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS,
        rate_limited_endpoints=HTTPX_RATE_LIMITED_PATTERNS,
        rate_limit_interval=15.0,
        redact_request_urls=True,
    )


_HTTPX_FILTER_MARKER = "_neko_httpx_filter_installed"


def install_httpx_filter() -> None:
    """Filter both host HTTP traffic and libraries that still depend on httpx.

    Several services can share one process (launcher merged mode, the plugin
    server embedded in the Agent Server), and each may reach this call; the
    marker keeps a single filter instance so rate-limit state is not split.
    """
    for name in ("httpx2", "httpx"):
        httpx_logger = logging.getLogger(name)
        if not getattr(httpx_logger, _HTTPX_FILTER_MARKER, False):
            httpx_logger.addFilter(create_httpx_filter())
            setattr(httpx_logger, _HTTPX_FILTER_MARKER, True)


def _ensure_shared_parent_logger(config, service_logger):
    """Attach the same handlers as the service logger to the APP_NAME parent logger.

    Configured only once per process (idempotent). This way shared loggers created by
    get_module_logger(__name__) (without service_name), like N.E.K.O.utils.xxx, also
    write to the log files correctly.
    """
    app_logger = logging.getLogger(config.app_name)
    if app_logger.handlers:
        return
    app_logger.setLevel(service_logger.level)
    app_logger.propagate = False
    for handler in service_logger.handlers:
        app_logger.addHandler(handler)


def get_module_logger(module_name: str, service_name: str = None) -> logging.Logger:
    """Get a module-level logger bound to the given service's log file.

    Via Python logging's hierarchical propagation, child loggers automatically inherit
    the parent logger's file handler — no per-module configuration needed.

    Args:
        module_name: module name, usually __name__.
        service_name: owning service name (e.g. "Main", "Agent", "Memory").
                      When None, creates a shared logger (under APP_NAME).

    Examples:
        # a module belonging to the Main service
        logger = get_module_logger(__name__, "Main")   # → N.E.K.O.Main.main_logic.core

        # a utility module shared across services
        logger = get_module_logger(__name__)            # → N.E.K.O.utils.config_manager
    """
    if service_name:
        return logging.getLogger(f"{APP_NAME}.{service_name}.{module_name}")
    return logging.getLogger(f"{APP_NAME}.{module_name}")


# Export primary interfaces.
__all__ = [
    'RobustLoggerConfig', 
    'EnhancedLogger', 
    'setup_logging',
    'create_log_formatter',
    'mark_project_handler',
    'format_log_message',
    'install_message_formatting',
    'get_module_logger',
    # Rate limiting.
    'RateLimitedEndpointFilter',
    'ThrottledLogger',
    # Predefined configurations.
    'MAIN_SERVER_SUPPRESSED_ENDPOINTS',
    'MAIN_SERVER_RATE_LIMITED_ENDPOINTS',
    'AGENT_SERVER_SUPPRESSED_ENDPOINTS',
    'AGENT_SERVER_RATE_LIMITED_ENDPOINTS',
    'HTTPX_SUPPRESSED_PATTERNS',
    'HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS',
    'HTTPX_RATE_LIMITED_PATTERNS',
    # Factory functions.
    'create_main_server_filter',
    'create_agent_server_filter',
    'create_httpx_filter',
    'install_httpx_filter',
]


if __name__ == "__main__":
    # Test code.
    logger, config = setup_logging("TestApp")
    
    logger.debug("这是一条debug消息")
    logger.info("这是一条info消息")
    logger.warning("这是一条warning消息")
    logger.error("这是一条error消息")
    
    print(f"\n日志已保存到: {config.get_log_file_path()}")
