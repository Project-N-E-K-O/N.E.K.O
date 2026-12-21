"""Plugin-facing stdlib adapter and explicit host bootstrap.

Host entrypoints install handlers through the shared logging backend. SDK lookup
is side-effect-free. Historical bind/opt/brace calling conventions are adapted
here, so plugins keep one public interface and one persistence implementation.
"""
from __future__ import annotations

import contextvars
import copy
import io
import logging
import logging.handlers
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import os
import re
import sys
import threading
import traceback
from enum import Enum
from pathlib import Path
from typing import Any, Optional


# ──────────────────────────────────────────────────────────────────────────
# LogLevel enum preserves legacy SDK APIs, mapping to stdlib integer levels.
# ──────────────────────────────────────────────────────────────────────────

class LogLevel(str, Enum):
    TRACE = "TRACE"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


_LEVEL_TO_INT = {
    LogLevel.TRACE: logging.DEBUG,  # stdlib lacks TRACE; map to DEBUG.
    LogLevel.DEBUG: logging.DEBUG,
    LogLevel.INFO: logging.INFO,
    LogLevel.WARNING: logging.WARNING,
    LogLevel.ERROR: logging.ERROR,
    LogLevel.CRITICAL: logging.CRITICAL,
}


def _level_to_int(level: Any) -> int:
    if isinstance(level, int):
        return level
    if isinstance(level, LogLevel):
        return _LEVEL_TO_INT[level]
    if isinstance(level, str):
        try:
            return _LEVEL_TO_INT[LogLevel(level.upper())]
        except (KeyError, ValueError):
            mapped = logging.getLevelName(level.upper())
            return mapped if isinstance(mapped, int) else logging.INFO
    return logging.INFO


def _get_log_level() -> LogLevel:
    raw = os.getenv("NEKO_LOG_LEVEL", "INFO").upper()
    try:
        return LogLevel(raw)
    except ValueError:
        return LogLevel.INFO


# ──────────────────────────────────────────────────────────────────────────
# Legacy global constants; new code uses utils.logger_config directly.
# ──────────────────────────────────────────────────────────────────────────

LOG_LEVEL = _get_log_level()
# LOG_DIR is a compatibility stub only; never write there. RobustLoggerConfig
# automatically selects writable Documents/N.E.K.O/logs/.
LOG_DIR = Path(os.getenv("NEKO_LOG_DIR", "log"))
LOG_MAX_SIZE = os.getenv("NEKO_LOG_MAX_SIZE", "10 MB")
LOG_RETENTION = os.getenv("NEKO_LOG_RETENTION", "7 days")
LOG_COMPRESSION = os.getenv("NEKO_LOG_COMPRESSION", "gz")

# Retain legacy loguru format constants for imports, unused by stdlib.
FORMAT_CONSOLE = (
    "{asctime} | {levelname:<8} | {name:<20} | {message}"
)
FORMAT_FILE = FORMAT_CONSOLE
FORMAT_CONSOLE_SIMPLE = "{asctime} | {levelname:<8} | {message}"
FORMAT_FILE_SIMPLE = FORMAT_CONSOLE_SIMPLE


def get_plugin_format_console(plugin_id: str) -> str:
    return f"{{asctime}} | {{levelname:<8}} | [{plugin_id}] {{message}}"


def get_plugin_format_file(plugin_id: str) -> str:
    return get_plugin_format_console(plugin_id)


# ──────────────────────────────────────────────────────────────────────────
# Sensitive-information filtering.
# ──────────────────────────────────────────────────────────────────────────

_QUOTED_OR_TOKEN_VALUE = (
    r'(?:"(?:\\.|[^"\\\r\n])*"?'
    r"|'(?:\\.|[^'\\\r\n])*'?"
    r'|[^"\'\s]+)'
)
REDACT_PATTERNS = [
    re.compile(rf'(password|passwd|pwd)["\']?\s*[:=]\s*{_QUOTED_OR_TOKEN_VALUE}', re.I),
    re.compile(rf'(token|api_key|apikey|secret)["\']?\s*[:=]\s*{_QUOTED_OR_TOKEN_VALUE}', re.I),
    re.compile(
        rf'(authorization|auth)["\']?\s*[:=]\s*(?:(?:bearer|basic)\s+)?{_QUOTED_OR_TOKEN_VALUE}',
        re.I,
    ),
]
_SENSITIVE_EXTRA_KEY_RE = re.compile(
    r"(?:^|_)(?:password|passwd|pwd|token|api_key|apikey|secret|authorization|auth)$",
    re.I,
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_STANDARD_LOG_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime", "taskName"}
_HANDLER_WRAP_LOCK = threading.Lock()
_HANDLER_WRAP_LOCK_PID = os.getpid()


def _reset_handler_wrap_lock_in_child() -> None:
    global _HANDLER_WRAP_LOCK, _HANDLER_WRAP_LOCK_PID
    _HANDLER_WRAP_LOCK = threading.Lock()
    _HANDLER_WRAP_LOCK_PID = os.getpid()


def _handler_wrap_lock() -> threading.Lock:
    global _HANDLER_WRAP_LOCK, _HANDLER_WRAP_LOCK_PID
    if _HANDLER_WRAP_LOCK_PID != os.getpid():
        _HANDLER_WRAP_LOCK = threading.Lock()
        _HANDLER_WRAP_LOCK_PID = os.getpid()
    return _HANDLER_WRAP_LOCK


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_handler_wrap_lock_in_child)

_THIS_FILE = os.path.abspath(__file__)
_LOGGING_PACKAGE_DIRS = frozenset(os.path.abspath(p) for p in logging.__path__)


def _is_sensitive_extra_key(key: str) -> bool:
    normalized = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key).replace("-", "_")
    return bool(_SENSITIVE_EXTRA_KEY_RE.search(normalized))


def _redact_sensitive(message: str) -> str:
    for pattern in REDACT_PATTERNS:
        message = pattern.sub(r'\1=***REDACTED***', message)
    return message


def _redact_bytes_if_sensitive(data: bytes | bytearray) -> bytes | bytearray:
    raw = bytes(data)
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw.decode("latin-1")
        redacted = _redact_sensitive(decoded)
        if redacted == decoded:
            return data
        return redacted.encode("latin-1")
    redacted = _redact_sensitive(decoded)
    if redacted == decoded:
        return data
    return redacted.encode("utf-8")


def _normalize_http_key(key: Any) -> str | None:
    if isinstance(key, str):
        return key
    if isinstance(key, (bytes, bytearray)):
        return bytes(key).decode("utf-8", errors="replace")
    return None


def _args_may_contain_sensitive(args: Any, _seen: set[int] | None = None) -> bool:
    """Inspect percent-format args without calling str() on arbitrary objects."""
    if isinstance(args, str):
        return _redact_sensitive(args) != args
    if isinstance(args, (bytes, bytearray)):
        return _redact_bytes_if_sensitive(args) != args
    if _seen is None:
        _seen = set()
    if isinstance(args, Mapping):
        obj_id = id(args)
        if obj_id in _seen:
            return False
        _seen.add(obj_id)
        for key, value in args.items():
            if (
                isinstance(key, str)
                and _is_sensitive_extra_key(key)
                and value is not None
                and value != ""
            ):
                return True
            if _args_may_contain_sensitive(value, _seen):
                return True
        return False
    if isinstance(args, (tuple, list)):
        obj_id = id(args)
        if obj_id in _seen:
            return False
        _seen.add(obj_id)
        return any(_args_may_contain_sensitive(item, _seen) for item in args)
    if isinstance(args, BaseException):
        obj_id = id(args)
        if obj_id in _seen:
            return False
        _seen.add(obj_id)
        if _args_may_contain_sensitive(args.args, _seen):
            return True
        notes = getattr(args, "__notes__", ())
        if isinstance(notes, (tuple, list)) and _args_may_contain_sensitive(notes, _seen):
            return True
        sub_exceptions = getattr(args, "exceptions", ())
        if isinstance(sub_exceptions, (tuple, list)) and _args_may_contain_sensitive(sub_exceptions, _seen):
            return True
        if args.__cause__ is not None and _args_may_contain_sensitive(args.__cause__, _seen):
            return True
        if args.__context__ is not None and _args_may_contain_sensitive(args.__context__, _seen):
            return True
        return False
    return False


def _redact_format_arg_value(value: Any, _memo: dict[int, Any] | None = None) -> Any:
    if isinstance(value, str):
        return _redact_sensitive(value)
    if isinstance(value, (bytes, bytearray)):
        return _redact_bytes_if_sensitive(value)
    if _memo is None:
        _memo = {}
    if isinstance(value, Mapping):
        return _redact_extra_mapping(value, _memo)
    if isinstance(value, list):
        obj_id = id(value)
        if obj_id in _memo:
            return _memo[obj_id]
        redacted_list: list[Any] = []
        _memo[obj_id] = redacted_list
        redacted_list.extend(_redact_format_arg_value(item, _memo) for item in value)
        return redacted_list
    if isinstance(value, tuple):
        obj_id = id(value)
        if obj_id in _memo:
            return _memo[obj_id]
        redacted_tuple = tuple(_redact_format_arg_value(item, _memo) for item in value)
        _memo[obj_id] = redacted_tuple
        return redacted_tuple
    if isinstance(value, BaseException):
        if _args_may_contain_sensitive(value):
            try:
                return _redact_sensitive(str(value))
            except Exception:
                return f"<{type(value).__name__}>"
        return value
    return value


def _redact_extra_mapping(
    extra: Mapping[Any, Any],
    _memo: dict[int, Any] | None = None,
) -> dict[Any, Any]:
    if _memo is None:
        _memo = {}
    obj_id = id(extra)
    if obj_id in _memo:
        return _memo[obj_id]
    redacted: dict[Any, Any] = {}
    _memo[obj_id] = redacted
    for key, value in extra.items():
        if isinstance(key, str) and _is_sensitive_extra_key(key):
            if value is not None and value != "":
                redacted[key] = "***REDACTED***"
            else:
                redacted[key] = value
        else:
            redacted[key] = (
                _redact_format_arg_value(value, _memo)
                if _args_may_contain_sensitive(value)
                else value
            )
    return redacted


def _redact_format_args(args: Any) -> Any:
    if isinstance(args, Mapping):
        return _redact_extra_mapping(args)
    if isinstance(args, tuple):
        return tuple(_redact_format_arg_value(item) for item in args)
    if isinstance(args, list):
        return [_redact_format_arg_value(item) for item in args]
    return _redact_format_arg_value(args)


def _redact_record_extras(record: logging.LogRecord) -> None:
    """Redact sensitive custom LogRecord extras regardless of caller entry point."""
    for key, value in list(record.__dict__.items()):
        if isinstance(key, str) and (key in _STANDARD_LOG_RECORD_ATTRS or key.startswith("_neko_")):
            continue
        if isinstance(key, str) and _is_sensitive_extra_key(key):
            if value is not None and value != "":
                record.__dict__[key] = "***REDACTED***"
        elif isinstance(value, str):
            redacted = _redact_sensitive(value)
            if redacted != value:
                record.__dict__[key] = redacted
        elif isinstance(value, (bytes, bytearray)):
            redacted_bytes = _redact_bytes_if_sensitive(value)
            if redacted_bytes != value:
                record.__dict__[key] = redacted_bytes
        elif isinstance(value, (Mapping, tuple, list, BaseException)) and _args_may_contain_sensitive(value):
            record.__dict__[key] = _redact_format_arg_value(value)


def _redact_record_message(record: logging.LogRecord) -> None:
    """Redact string and non-string messages and mask sensitive args before interpolation."""
    sensitive_args = bool(record.args) and _args_may_contain_sensitive(record.args)
    if isinstance(record.msg, str):
        if record.args:
            if sensitive_args:
                safe_args = _redact_format_args(record.args)
                try:
                    rendered = record.msg % safe_args
                except Exception:
                    record.msg = _redact_sensitive(record.msg)
                    record.args = ()
                else:
                    record.msg = _redact_sensitive(rendered)
                    record.args = ()
            else:
                redacted_template = _redact_sensitive(record.msg)
                try:
                    rendered = record.getMessage()
                except Exception:
                    if redacted_template != record.msg:
                        record.msg = redacted_template
                        record.args = ()
                else:
                    redacted = _redact_sensitive(rendered)
                    if redacted != rendered or redacted_template != record.msg:
                        record.msg = redacted
                        record.args = ()
        else:
            redacted_msg = _redact_sensitive(record.msg)
            if redacted_msg != record.msg:
                record.msg = redacted_msg
        return

    if isinstance(record.msg, Mapping) and _args_may_contain_sensitive(record.msg):
        safe_msg_str = _redact_sensitive(str(_redact_extra_mapping(record.msg)))
        if record.args:
            safe_args = _redact_format_args(record.args) if sensitive_args else record.args
            try:
                rendered = safe_msg_str % safe_args
            except Exception:
                record.msg = safe_msg_str
                record.args = ()
            else:
                record.msg = _redact_sensitive(rendered)
                record.args = ()
        else:
            record.msg = safe_msg_str
        return

    if sensitive_args:
        safe_args = _redact_format_args(record.args)
        try:
            raw_msg_text = str(record.msg)
        except Exception:
            record.msg = f"<{type(record.msg).__name__}>"
            record.args = ()
        else:
            try:
                rendered = raw_msg_text % safe_args
            except Exception:
                record.msg = _redact_sensitive(raw_msg_text)
                record.args = ()
            else:
                record.msg = _redact_sensitive(rendered)
                record.args = ()
        return

    try:
        raw_msg_text = str(record.msg)
    except Exception:
        return

    if record.args:
        try:
            rendered = raw_msg_text % record.args
        except Exception:
            redacted_msg = _redact_sensitive(raw_msg_text)
            if redacted_msg != raw_msg_text:
                record.msg = redacted_msg
                record.args = ()
        else:
            redacted = _redact_sensitive(rendered)
            if redacted != rendered or _redact_sensitive(raw_msg_text) != raw_msg_text:
                record.msg = redacted
                record.args = ()
    else:
        redacted = _redact_sensitive(raw_msg_text)
        if redacted != raw_msg_text:
            record.msg = redacted


def _emit_redacted_handle_error(record: logging.LogRecord) -> None:
    """Mirror Handler.handleError into a private buffer and redact exception chains."""
    if not (logging.raiseExceptions and sys.stderr):
        return
    t, v, tb = sys.exc_info()
    buf = io.StringIO()
    try:
        buf.write("--- Logging error ---\n")
        if t is not None:
            traceback.print_exception(t, v, tb, None, buf)
        buf.write("Call stack:\n")
        frame = tb.tb_frame if tb is not None else None
        while frame and (
            os.path.abspath(os.path.dirname(frame.f_code.co_filename)) in _LOGGING_PACKAGE_DIRS
            or os.path.abspath(frame.f_code.co_filename) == _THIS_FILE
        ):
            frame = frame.f_back
        if frame:
            traceback.print_stack(frame, file=buf)
        else:
            buf.write("Logged from file %s, line %s\n" % (record.filename, record.lineno))
        try:
            buf.write("Message: %r\nArguments: %s\n" % (record.msg, record.args))
        except RecursionError:
            raise
        except Exception:
            buf.write(
                "Unable to print the message and arguments"
                " - possible formatting error.\nUse the"
                " traceback above to help find the error.\n"
            )
        try:
            sys.stderr.write(_redact_sensitive(buf.getvalue()))
        except OSError:
            pass
    finally:
        del t, v, tb


def _handler_needs_wrapping(handler: logging.Handler) -> bool:
    if not getattr(handler.format, "_neko_redacting_format", False):
        return True
    if not getattr(handler.emit, "_neko_isolating_emit", False):
        return True
    h_dict = getattr(handler, "__dict__", None)
    if isinstance(h_dict, dict) and "handleError" not in h_dict:
        if type(handler).handleError is logging.Handler.handleError or (
            isinstance(handler, logging.handlers.SocketHandler)
            and type(handler).handleError is logging.handlers.SocketHandler.handleError
        ):
            return True
    if (
        isinstance(handler, logging.handlers.HTTPHandler)
        and not getattr(handler.mapLogRecord, "_neko_redacting_map_record", False)
    ):
        return True
    if isinstance(handler, logging.handlers.MemoryHandler) and (
        not getattr(handler.flush, "_neko_redacting_flush", False)
        or not getattr(handler.setTarget, "_neko_redacting_set_target", False)
    ):
        return True
    return False


def _sanitize_http_kv(key: Any, value: Any, record: logging.LogRecord) -> tuple[bool, Any]:
    norm_key = _normalize_http_key(key)
    if norm_key == "_neko_plugin_redact":
        return False, None
    if norm_key == "exc_info":
        return True, None
    if record.exc_info is not None and value is record.exc_info:
        return True, record.exc_text
    if norm_key is not None and _is_sensitive_extra_key(norm_key):
        if value is None or value == "" or value == b"":
            return True, value
        return True, (
            b"***REDACTED***" if isinstance(value, (bytes, bytearray)) else "***REDACTED***"
        )
    if isinstance(value, str):
        return True, _redact_sensitive(value)
    if isinstance(value, (bytes, bytearray)):
        return True, _redact_bytes_if_sensitive(value)
    if isinstance(value, (Mapping, tuple, list, BaseException)) and _args_may_contain_sensitive(value):
        return True, _redact_format_arg_value(value)
    return True, value


def _ensure_handler_output_redaction(
    handler: logging.Handler,
    _seen: set[int] | None = None,
) -> None:
    """Wrap handler boundaries idempotently for format, emit, handleError, and HTTP serialization."""
    if _seen is None:
        _seen = set()
    handler_id = id(handler)
    if handler_id in _seen:
        return
    _seen.add(handler_id)

    if _handler_needs_wrapping(handler):
        with _handler_wrap_lock():
            orig_format = handler.format
            if not getattr(orig_format, "_neko_redacting_format", False):

                def _redacting_handler_format(record: logging.LogRecord) -> str:
                    target_record, should_redact = _prepare_record_for_handler(handler, record)
                    if not should_redact:
                        return orig_format(record)
                    rendered = orig_format(target_record)
                    if isinstance(getattr(handler, "formatter", None), _RedactingLogFormatter):
                        return rendered
                    if isinstance(target_record.exc_text, str):
                        redacted_exc_text = _redact_sensitive(target_record.exc_text)
                        if redacted_exc_text != target_record.exc_text:
                            target_record.exc_text = redacted_exc_text
                    return _redact_sensitive(rendered)

                _redacting_handler_format._neko_redacting_format = True  # type: ignore[attr-defined]
                try:
                    handler.format = _redacting_handler_format  # type: ignore[method-assign]
                except (AttributeError, TypeError):
                    pass

            orig_emit = handler.emit
            if not getattr(orig_emit, "_neko_isolating_emit", False):

                def _isolating_handler_emit(record: logging.LogRecord) -> None:
                    target_record, should_redact = _prepare_record_for_handler(handler, record)
                    if not should_redact:
                        return orig_emit(record)
                    orig_exc_text = target_record.exc_text
                    try:
                        return orig_emit(target_record)
                    finally:
                        if orig_exc_text is None and target_record.exc_info:
                            target_record.exc_text = None

                _isolating_handler_emit._neko_isolating_emit = True  # type: ignore[attr-defined]
                try:
                    handler.emit = _isolating_handler_emit  # type: ignore[method-assign]
                except (AttributeError, TypeError):
                    pass

            h_dict = getattr(handler, "__dict__", None)
            if isinstance(h_dict, dict) and "handleError" not in h_dict:
                handler_cls = type(handler)
                if handler_cls.handleError is logging.Handler.handleError:
                    orig_handle_error = handler.handleError

                    def _redacting_handle_error(record: logging.LogRecord) -> None:
                        target_record, should_redact = _prepare_record_for_handler(handler, record)
                        if not should_redact:
                            return orig_handle_error(record)
                        _emit_redacted_handle_error(target_record)

                    _redacting_handle_error._neko_redacting_handle_error = True  # type: ignore[attr-defined]
                    try:
                        handler.handleError = _redacting_handle_error  # type: ignore[method-assign]
                    except (AttributeError, TypeError):
                        pass
                elif (
                    isinstance(handler, logging.handlers.SocketHandler)
                    and handler_cls.handleError is logging.handlers.SocketHandler.handleError
                ):
                    orig_handle_error = handler.handleError

                    def _redacting_socket_handle_error(record: logging.LogRecord) -> None:
                        target_record, should_redact = _prepare_record_for_handler(handler, record)
                        if not should_redact or (handler.closeOnError and handler.sock):
                            return orig_handle_error(target_record if should_redact else record)
                        _emit_redacted_handle_error(target_record)

                    _redacting_socket_handle_error._neko_redacting_handle_error = True  # type: ignore[attr-defined]
                    try:
                        handler.handleError = _redacting_socket_handle_error  # type: ignore[method-assign]
                    except (AttributeError, TypeError):
                        pass

            if isinstance(handler, logging.handlers.HTTPHandler):
                orig_map_record = handler.mapLogRecord
                if not getattr(orig_map_record, "_neko_redacting_map_record", False):

                    def _redacting_map_log_record(record: logging.LogRecord) -> Any:
                        target_record, should_redact = _prepare_record_for_handler(handler, record)
                        if not should_redact:
                            return orig_map_record(record)
                        if target_record.exc_info and not target_record.exc_text:
                            try:
                                handler.format(target_record)
                            except Exception:
                                pass
                        mapped = orig_map_record(target_record)
                        if isinstance(mapped, Mapping):
                            sanitized: dict[Any, Any] = {}
                            for key, value in mapped.items():
                                keep, safe_value = _sanitize_http_kv(key, value, target_record)
                                if keep:
                                    sanitized[key] = safe_value
                            return sanitized
                        if isinstance(mapped, (list, tuple)):
                            sanitized_seq: list[Any] = []
                            for item in mapped:
                                if isinstance(item, (tuple, list)) and len(item) == 2:
                                    k, v = item
                                    keep, safe_v = _sanitize_http_kv(k, v, target_record)
                                    if keep:
                                        sanitized_seq.append(
                                            [k, safe_v] if isinstance(item, list) else (k, safe_v)
                                        )
                                else:
                                    sanitized_seq.append(item)
                            return tuple(sanitized_seq) if isinstance(mapped, tuple) else sanitized_seq
                        return mapped

                    _redacting_map_log_record._neko_redacting_map_record = True  # type: ignore[attr-defined]
                    try:
                        handler.mapLogRecord = _redacting_map_log_record  # type: ignore[method-assign]
                    except (AttributeError, TypeError):
                        pass

            if isinstance(handler, logging.handlers.MemoryHandler):
                orig_set_target = handler.setTarget
                if not getattr(orig_set_target, "_neko_redacting_set_target", False):

                    def _redacting_set_target(target: Any) -> None:
                        if isinstance(target, logging.Handler):
                            _ensure_handler_output_redaction(target)
                        return orig_set_target(target)

                    _redacting_set_target._neko_redacting_set_target = True  # type: ignore[attr-defined]
                    try:
                        handler.setTarget = _redacting_set_target  # type: ignore[method-assign]
                    except (AttributeError, TypeError):
                        pass

                orig_flush = handler.flush
                if not getattr(orig_flush, "_neko_redacting_flush", False):

                    def _redacting_memory_flush() -> None:
                        target_handler = getattr(handler, "target", None)
                        if isinstance(target_handler, logging.Handler):
                            _ensure_handler_output_redaction(target_handler)
                        return orig_flush()

                    _redacting_memory_flush._neko_redacting_flush = True  # type: ignore[attr-defined]
                    try:
                        handler.flush = _redacting_memory_flush  # type: ignore[method-assign]
                    except (AttributeError, TypeError):
                        pass

    if isinstance(handler, logging.handlers.MemoryHandler):
        target = getattr(handler, "target", None)
        if isinstance(target, logging.Handler):
            _ensure_handler_output_redaction(target, _seen)


def _find_existing_logger(logger_name: str) -> logging.Logger | None:
    logger_dict = logging.Logger.manager.loggerDict
    if logger_name:
        candidate = logger_dict.get(logger_name)
        if isinstance(candidate, logging.Logger):
            return candidate
        parent_name = logger_name
        while "." in parent_name:
            parent_name = parent_name.rsplit(".", 1)[0]
            parent = logger_dict.get(parent_name)
            if isinstance(parent, logging.Logger):
                return parent
    root = logging.root
    return root if isinstance(root, logging.Logger) else None


def _logger_chain_has_redacting_filter(logger_name: str) -> bool:
    lg = _find_existing_logger(logger_name)
    while lg is not None:
        if _REDACTING_FILTER in lg.filters:
            return True
        lg = lg.parent
    return False


def _ensure_logger_chain_format_redaction(logger_name: str) -> None:
    lg = _find_existing_logger(logger_name)
    while lg is not None:
        for handler in lg.handlers:
            _ensure_handler_output_redaction(handler)
        if not lg.propagate:
            break
        lg = lg.parent


def _redact_record_fields(record: logging.LogRecord) -> None:
    _redact_record_message(record)
    _redact_record_extras(record)
    if isinstance(record.exc_text, str):
        redacted_exc_text = _redact_sensitive(record.exc_text)
        if redacted_exc_text != record.exc_text:
            record.exc_text = redacted_exc_text
    if isinstance(record.stack_info, str):
        redacted_stack = _redact_sensitive(record.stack_info)
        if redacted_stack != record.stack_info:
            record.stack_info = redacted_stack
    record._neko_plugin_redact = True  # type: ignore[attr-defined]


def _apply_plugin_record_redaction(record: logging.LogRecord) -> None:
    _redact_record_fields(record)
    _ensure_logger_chain_format_redaction(record.name)


def _make_redacted_record_copy(record: logging.LogRecord) -> logging.LogRecord:
    redacted_copy = copy.copy(record)
    _redact_record_fields(redacted_copy)
    return redacted_copy


def _prepare_record_for_handler(
    handler: logging.Handler,
    record: logging.LogRecord,
) -> tuple[logging.LogRecord, bool]:
    if getattr(record, "_neko_plugin_redact", False):
        _redact_record_fields(record)
        return record, True
    if _logger_chain_has_redacting_filter(record.name):
        _apply_plugin_record_redaction(record)
        return record, True
    if getattr(handler, "_neko_owned", False):
        return _make_redacted_record_copy(record), True
    return record, False


class _RedactingLogFilter(logging.Filter):
    """Redact formatted messages, extras, args, and tracebacks before any handler emits."""

    def filter(self, record: logging.LogRecord) -> bool:
        _apply_plugin_record_redaction(record)
        return True


_REDACTING_FILTER = _RedactingLogFilter()


def _is_redacting_record_factory_installed() -> bool:
    current = logging.getLogRecordFactory()
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "_neko_redacting_record_factory", False):
            return True
        current = getattr(current, "__wrapped__", None)
    return False


def _make_redacting_record_factory(previous: Any) -> Any:
    def _neko_redacting_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        name = args[0] if args else kwargs.get("name")
        if isinstance(name, str) and _logger_chain_has_redacting_filter(name):
            child_lg = _find_existing_logger(name)
            if child_lg is not None and _REDACTING_FILTER not in child_lg.filters:
                with _handler_wrap_lock():
                    if _REDACTING_FILTER not in child_lg.filters:
                        child_lg.addFilter(_REDACTING_FILTER)
            _ensure_logger_chain_format_redaction(name)
        return previous(*args, **kwargs)

    _neko_redacting_record_factory._neko_redacting_record_factory = True  # type: ignore[attr-defined]
    _neko_redacting_record_factory.__wrapped__ = previous  # type: ignore[attr-defined]
    return _neko_redacting_record_factory


def _install_redacting_log_record_factory() -> None:
    if _is_redacting_record_factory_installed():
        return
    with _handler_wrap_lock():
        if _is_redacting_record_factory_installed():
            return
        previous = logging.getLogRecordFactory()
        logging.setLogRecordFactory(_make_redacting_record_factory(previous))


class _RedactingLogFormatter(logging.Formatter):
    """Wrap a formatter so rendered log messages and tracebacks are redacted."""

    def __init__(self, inner: logging.Formatter) -> None:
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        target_record = record
        if getattr(record, "_neko_plugin_redact", False):
            _redact_record_fields(record)
        elif _logger_chain_has_redacting_filter(record.name):
            _apply_plugin_record_redaction(record)
        else:
            target_record = _make_redacted_record_copy(record)
        rendered = self._inner.format(target_record)
        if isinstance(target_record.exc_text, str):
            redacted_exc_text = _redact_sensitive(target_record.exc_text)
            if redacted_exc_text != target_record.exc_text:
                target_record.exc_text = redacted_exc_text
        return _redact_sensitive(rendered)


def _wrap_handler_formatter(handler: logging.Handler) -> None:
    from utils.logger_config import create_log_formatter

    formatter = handler.formatter or create_log_formatter()
    if not isinstance(formatter, _RedactingLogFormatter):
        handler.setFormatter(_RedactingLogFormatter(formatter))


# Runtime ownership is process-local. SDK lookup stays pure; legacy SDK users
# without a host runner initialize on explicit setup or on their first record.
_runtime_pid: int | None = None
_runtime_service: str | None = None
_runtime_result: Any = None
_runtime_owns_root = False
_runtime_lock = threading.RLock()
_runtime_lock_pid = os.getpid()
_active_tenant_services: dict[str, str] = {}
_active_tenant_services_pid: int = os.getpid()
_PLUGIN_LOG_SERVICE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_neko_plugin_log_service",
    default=None,
)


def _active_tenant_services_snapshot() -> dict[str, str]:
    if _active_tenant_services_pid != os.getpid() or not _active_tenant_services:
        return {}
    return dict(_active_tenant_services)


def _has_active_service_namespace(app_name: str, service_name: str) -> bool:
    if _runtime_pid == os.getpid() and _runtime_service == service_name:
        return True
    candidate = logging.Logger.manager.loggerDict.get(f"{app_name}.{service_name}")
    return isinstance(candidate, logging.Logger) and bool(candidate.handlers)


@contextmanager
def plugin_log_service_scope(service_name: str | None) -> Iterator[None]:
    """Bind the active plugin log service name for the current task/thread context."""
    normalized = service_name.strip() if isinstance(service_name, str) and service_name.strip() else None
    token = _PLUGIN_LOG_SERVICE.set(normalized)
    try:
        yield
    finally:
        _PLUGIN_LOG_SERVICE.reset(token)


def _process_lock():
    global _runtime_lock, _runtime_lock_pid
    if _runtime_lock_pid != os.getpid():
        # A fork may copy a lock held by another parent thread.
        _runtime_lock = threading.RLock()
        _runtime_lock_pid = os.getpid()
    return _runtime_lock


def _bind_process_logging(base_logger: logging.Logger, previous_handlers=()) -> None:
    """Retarget inherited project sinks in a dedicated plugin process.

    Rebind the handlers rather than clearing logger objects: cached Main/Agent
    loggers may deliberately stop propagation and still need a working outlet.
    The containing application's process never calls this operation.
    """
    from config import APP_NAME
    from plugin._logging_runtime import (
        all_loggers as _all_loggers, close_unbound_handlers as _close_unbound_handlers,
        is_inherited_handler as _is_inherited_handler, replace_handlers as _replace_handlers,
    )

    handlers = [h for h in base_logger.handlers if getattr(h, "_neko_owned", False)]
    inherited = {h for lg in _all_loggers() for h in lg.handlers if _is_inherited_handler(h)}
    retired = set(previous_handlers) | inherited
    for target in _all_loggers():
        selected = retired if target.name == APP_NAME or target.name.startswith(APP_NAME + ".") else inherited
        _replace_handlers(target, selected, handlers)
    shared = logging.getLogger(APP_NAME)
    shared.setLevel(base_logger.level)
    shared.propagate = False
    root = logging.getLogger()
    retired.update(h for target in (shared, root) for h in target.handlers
                   if getattr(h, "_neko_owned", False) and h not in handlers)
    for target in (shared, root):
        target.handlers = [h for h in target.handlers if not getattr(h, "_neko_owned", False)] + handlers
    root.setLevel(base_logger.level)
    root._neko_sdk_bridge = None
    _close_unbound_handlers(retired)


def _active_file_handler(service_name: str) -> logging.FileHandler | None:
    """Inspect the currently attached canonical writer, including public reconfiguration."""
    from config import APP_NAME
    from utils.logging_layout import is_service_log_file

    for handler in logging.getLogger(f"{APP_NAME}.{service_name}").handlers:
        if isinstance(handler, logging.FileHandler) and getattr(handler, "_neko_owned", False):
            path = Path(handler.baseFilename)
            if is_service_log_file(path.name, service_name) and "_error.log" not in path.name:
                return handler
    return None


def _active_log_file(service_name: str) -> Path | None:
    handler = _active_file_handler(service_name)
    return Path(handler.baseFilename) if handler is not None else None


def setup_plugin_logging(service_name: str = "PluginServer", *, own_root: bool | None = None,
                         log_level: int = logging.INFO):
    """Initialize an embedded namespace or a dedicated plugin process.

    Official entrypoints retain their historical INFO default. SDK-only scripts
    pass their legacy environment level explicitly. File setup failure degrades
    to stderr, so logging cannot prevent plugin startup; explicit setup retries.
    """
    global _runtime_pid, _runtime_service, _runtime_result, _runtime_owns_root
    from config import APP_NAME
    from utils.logger_config import (EnhancedLogger, RobustLoggerConfig, mark_project_handler, create_log_formatter,
                                     create_console_stream_handler, install_httpx_filter, install_message_formatting)
    from plugin._logging_runtime import install_namespace_handlers

    with _process_lock():
        if own_root is None:
            own_root = (_runtime_pid == os.getpid() and _runtime_service == service_name
                        and _runtime_owns_root)
        if (_runtime_pid == os.getpid() and _runtime_service == service_name
                and _runtime_result is not None and _runtime_result[1] is not None
                and _runtime_owns_root == own_root and _runtime_result[0].level == log_level
                and _active_log_file(service_name) == _runtime_result[1].log_file.absolute()):
            os.environ["NEKO_PLUGIN_SERVICE_NAME"] = service_name
            return _runtime_result
        previous_handlers = [h for h in logging.getLogger(f"{APP_NAME}.{service_name}").handlers
                             if getattr(h, "_neko_owned", False)]
        install_message_formatting()
        config = None
        try:
            config = RobustLoggerConfig(service_name=service_name, log_level=log_level,
                                        log_subdir="plugin" if service_name.startswith("Plugin_") else None)
            base_logger = logging.getLogger(f"{APP_NAME}.{service_name}")
            handlers = list(config.iter_handlers(delay=True))
            for handler in handlers:
                _wrap_handler_formatter(handler)
                _ensure_handler_output_redaction(handler)
            install_namespace_handlers(base_logger, handlers, log_level)
            if _active_log_file(service_name) != config.log_file.absolute():
                # The backend tolerates file-open failures itself. A console-only
                # result must still be marked degraded and explicitly retryable.
                raise OSError("Primary plugin log file could not be opened")
        except Exception as error:
            config = None
            base_logger = logging.getLogger(f"{APP_NAME}.{service_name}")
            handler = create_console_stream_handler("stderr")
            handler.setFormatter(_RedactingLogFormatter(create_log_formatter()))
            mark_project_handler(handler)
            _ensure_handler_output_redaction(handler)
            install_namespace_handlers(base_logger, [handler], log_level)
            base_logger.warning("Plugin file logging unavailable (%s); using stderr", type(error).__name__)
        if own_root:
            _bind_process_logging(base_logger, previous_handlers)
        else:
            from plugin._logging_runtime import ensure_legacy_root_collection
            root = logging.getLogger()
            if getattr(root, "_neko_sdk_bridge", None) in root.handlers:
                ensure_legacy_root_collection(base_logger)
        if _REDACTING_FILTER not in base_logger.filters:
            base_logger.addFilter(_REDACTING_FILTER)
        for existing_handler in list(base_logger.handlers):
            _ensure_handler_output_redaction(existing_handler)
        prefix = f"{base_logger.name}."
        for candidate in list(logging.Logger.manager.loggerDict.values()):
            if isinstance(candidate, logging.Logger) and candidate.name.startswith(prefix):
                if _REDACTING_FILTER not in candidate.filters:
                    with _handler_wrap_lock():
                        if _REDACTING_FILTER not in candidate.filters:
                            candidate.addFilter(_REDACTING_FILTER)
                for child_handler in list(candidate.handlers):
                    _ensure_handler_output_redaction(child_handler)
        _install_redacting_log_record_factory()
        _runtime_pid, _runtime_service = os.getpid(), service_name
        _runtime_result = (EnhancedLogger(base_logger), config)
        _runtime_owns_root = own_root
        os.environ["NEKO_PLUGIN_SERVICE_NAME"] = service_name
        install_httpx_filter()
        return _runtime_result


def _ensure_sdk_logging() -> None:
    """Initialize legacy SDK persistence and its compatibility collection."""
    # The established runtime is immutable until explicit reconfiguration. Keep
    # the per-record path lock-free; a fork changes PID and takes the slow path.
    if _runtime_pid == os.getpid() and _runtime_result is not None:
        return
    from config import APP_NAME

    with _process_lock():
        if _runtime_pid == os.getpid() and _runtime_result is not None:
            return
        from plugin._logging_runtime import all_loggers, ensure_legacy_root_collection, is_inherited_handler

        service = os.getenv("NEKO_PLUGIN_SERVICE_NAME") or "Plugin"
        namespace = logging.getLogger(f"{APP_NAME}.{service}")
        inherited = any(is_inherited_handler(h) for lg in all_loggers() for h in lg.handlers)
        if namespace.handlers and not inherited:
            return  # Respect a logger explicitly configured by the containing app.
        result = setup_plugin_logging(service, own_root=inherited, log_level=_level_to_int(LOG_LEVEL))
        ensure_legacy_root_collection(result[0])


def ensure_plugin_log_collection():
    """Preserve historical third-party file collection at plugin app startup."""
    from plugin._logging_runtime import ensure_legacy_root_collection

    if _runtime_pid == os.getpid() and _runtime_result is not None:
        ensure_legacy_root_collection(_runtime_result[0])


def resolve_plugin_log_file(plugin_id: str) -> Path:
    """Inspect the attached writer; only cold paths infer a daily filename."""
    from plugin.logging_layout import plugin_log_service_name
    from utils.logging_layout import log_filename

    service = plugin_log_service_name(plugin_id)
    return _active_log_file(service) or (resolve_plugin_log_directory(log_subdir="plugin") / log_filename(service))


def resolve_plugin_log_directory(*, log_subdir: str | None = None) -> Path:
    """Use the actual attached writer; cold or degraded inspection stays pure."""
    from utils.logging_layout import log_subdirectory, resolve_log_directory

    service = _service_name()
    handler = _active_file_handler(service)
    if handler is not None:
        directory = Path(handler.baseFilename).parent
        own_directory = log_subdir == "plugin" if service.startswith("Plugin_") else log_subdir is None
        if own_directory:
            return directory
        base = getattr(handler, "_neko_log_root", None)
        if base is not None:
            return Path(base) / log_subdirectory(log_subdir)
    return resolve_log_directory(log_subdir=log_subdir)


def setup_tenant_plugin_logging(
    plugin_id: str,
    *,
    log_level: int = logging.INFO,
) -> tuple["PluginLoggerAdapter", Any]:
    """Configure an isolated per-plugin log namespace inside a shared worker process.

    Unlike ``setup_plugin_logging(..., own_root=True)``, this installs file/stderr
    handlers solely on ``<APP_NAME>.Plugin_<plugin_id>`` without taking over the
    root logger or overwriting process-global ``_runtime_service`` / env state.
    """
    from config import APP_NAME
    from plugin._logging_runtime import install_namespace_handlers
    from plugin.logging_layout import plugin_log_service_name
    from utils.logger_config import (
        RobustLoggerConfig,
        create_console_stream_handler,
        create_log_formatter,
        install_httpx_filter,
        install_message_formatting,
        mark_project_handler,
    )

    global _active_tenant_services_pid
    service_name = plugin_log_service_name(plugin_id)
    with _process_lock():
        if _active_tenant_services_pid != os.getpid():
            _active_tenant_services.clear()
            _active_tenant_services_pid = os.getpid()
        install_message_formatting()
        config = None
        base_logger = logging.getLogger(f"{APP_NAME}.{service_name}")
        try:
            config = RobustLoggerConfig(
                service_name=service_name,
                log_level=log_level,
                log_subdir="plugin",
            )
            handlers = list(config.iter_handlers(delay=True))
            for handler in handlers:
                _wrap_handler_formatter(handler)
                _ensure_handler_output_redaction(handler)
            install_namespace_handlers(base_logger, handlers, log_level)
            if _active_log_file(service_name) != config.log_file.absolute():
                raise OSError("Primary plugin log file could not be opened")
        except Exception as error:
            config = None
            handler = create_console_stream_handler("stderr")
            handler.setFormatter(_RedactingLogFormatter(create_log_formatter()))
            mark_project_handler(handler)
            _ensure_handler_output_redaction(handler)
            install_namespace_handlers(base_logger, [handler], log_level)
            base_logger.warning("Plugin file logging unavailable (%s); using stderr", type(error).__name__)
        if _REDACTING_FILTER not in base_logger.filters:
            base_logger.addFilter(_REDACTING_FILTER)
        for existing_handler in list(base_logger.handlers):
            _ensure_handler_output_redaction(existing_handler)
        _install_redacting_log_record_factory()
        install_httpx_filter()
        _active_tenant_services[plugin_id] = service_name

    adapter = PluginLoggerAdapter(
        f"plugin.{plugin_id}",
        extra={"plugin_id": plugin_id},
        service_name=service_name,
    )
    return adapter, config


def close_tenant_plugin_logging(plugin_id: str) -> None:
    """Close and detach owned handlers for one tenant plugin namespace."""
    global _active_tenant_services_pid
    from config import APP_NAME
    from plugin._logging_runtime import close_unbound_handlers
    from plugin.logging_layout import plugin_log_service_name

    service_name = plugin_log_service_name(plugin_id)
    with _process_lock():
        if _active_tenant_services_pid == os.getpid():
            _active_tenant_services.pop(plugin_id, None)
        else:
            _active_tenant_services.clear()
            _active_tenant_services_pid = os.getpid()
        base_logger = logging.getLogger(f"{APP_NAME}.{service_name}")
        owned = [h for h in list(base_logger.handlers) if getattr(h, "_neko_owned", False)]
        for handler in owned:
            base_logger.removeHandler(handler)
        if owned:
            close_unbound_handlers(owned)


def _service_name() -> str:
    scoped = _PLUGIN_LOG_SERVICE.get()
    if scoped:
        return scoped
    if _runtime_pid == os.getpid() and _runtime_service:
        return _runtime_service
    return os.getenv("NEKO_PLUGIN_SERVICE_NAME") or "Plugin"


# ──────────────────────────────────────────────────────────────────────────
#  PluginLoggerAdapter
#  -------------------------------------------------------------------------
# Preserve 1000+ legacy loguru-style plugin calls:
#    .info / .warning / .error / .debug / .critical / .exception
#   info("msg {}",x) -> the shared backend's formatting policy.
#   info("msg",key=value) -> stdlib extra.
#   bind(plugin_id=...) -> new adapter with extra.
#   opt(exception=True) -> temporary next-log exc_info wrapper.
#    .add / .remove / .configure → no-op
#   level(name) -> compatible LoguruLevel.
#   success/trace -> INFO/DEBUG.
#  -------------------------------------------------------------------------
# Compatibility only; new code must use stdlib styles:
#       logger.info(f"foo {x}")
#       logger.warning("bar", extra={"plugin_id": pid})
# ──────────────────────────────────────────────────────────────────────────

_LOGGER_KWARGS = {"exc_info", "stack_info", "stacklevel"}
_LOGURU_KW_BLACKLIST = {"colors", "lazy", "raw", "capture", "depth"}


class PluginLoggerAdapter:
    """Public logger adapter.

    Adapters created before host bootstrap resolve the explicit current service
    when used, so module-level SDK loggers follow child-process initialization.
    """

    __slots__ = ("_component", "_extra", "_opt_exc_info", "_service_name")

    def __init__(
        self,
        component: str,
        extra: Optional[dict] = None,
        opt_exc_info: Any = None,
        service_name: Optional[str] = None,
    ):
        self._component = component
        self._extra: dict = dict(extra) if extra else {}
        self._opt_exc_info = opt_exc_info  # Set only by opt(exception=...), effective once.
        self._service_name = (
            service_name.strip()
            if isinstance(service_name, str) and service_name.strip()
            else None
        )

    # -- Lazy underlying stdlib logger resolution --
    def _resolve_logger(self) -> logging.Logger:
        try:
            from config import APP_NAME as _app_name
        except Exception:
            _app_name = "N.E.K.O"
        service_name: str | None = None
        if self._service_name and _has_active_service_namespace(_app_name, self._service_name):
            service_name = self._service_name
        if not service_name:
            scoped = _PLUGIN_LOG_SERVICE.get()
            if scoped:
                service_name = scoped
        if not service_name:
            active_tenants = _active_tenant_services_snapshot()
            if active_tenants:
                extra_pid = self._extra.get("plugin_id")
                if isinstance(extra_pid, str):
                    candidate = active_tenants.get(extra_pid)
                    if candidate and _has_active_service_namespace(_app_name, candidate):
                        service_name = candidate
                if not service_name and self._component.startswith("plugin."):
                    for pid, candidate in sorted(
                        active_tenants.items(),
                        key=lambda item: len(item[0]),
                        reverse=True,
                    ):
                        if (
                            self._component == f"plugin.{pid}"
                            or self._component.startswith(f"plugin.{pid}.")
                        ) and _has_active_service_namespace(_app_name, candidate):
                            service_name = candidate
                            break
        if not service_name:
            service_name = _service_name()
        return logging.getLogger(f"{_app_name}.{service_name}.{self._component}")

    # -- Internal dispatch --
    def _log(self, level: int, msg: Any, args: tuple, kwargs: dict) -> None:
        _ensure_sdk_logging()
        resolved_logger = self._resolve_logger()
        if not resolved_logger.isEnabledFor(level):
            self._opt_exc_info = None
            return
        if _REDACTING_FILTER not in resolved_logger.filters:
            resolved_logger.addFilter(_REDACTING_FILTER)
        _install_redacting_log_record_factory()
        # Leave standard percent records intact for filters and handler error
        # handling. Only legacy brace calls need adapter-side interpolation.
        if args and isinstance(msg, str) and "{" in msg and "}" in msg:
            legacy_braces = "%" not in msg
            if not legacy_braces:
                percent_args = args[0] if len(args) == 1 and isinstance(args[0], Mapping) and args[0] else args
                try:
                    msg % percent_args
                except (TypeError, ValueError):
                    legacy_braces = True
                except Exception:
                    pass  # Keep conversion failures inside standard handlers.
            if legacy_braces:
                from utils.logger_config import format_log_message

                brace_args = _redact_format_args(args) if _args_may_contain_sensitive(args) else args
                try:
                    msg, args = format_log_message(msg, brace_args), ()
                except Exception:
                    pass  # Standard handlers own formatting failures.

        if not args and isinstance(msg, str):
            msg = _redact_sensitive(msg)

        std_kwargs: dict[str, Any] = {}
        for key in list(kwargs):
            if key in _LOGGER_KWARGS:
                std_kwargs[key] = kwargs.pop(key)
            elif key in _LOGURU_KW_BLACKLIST:
                kwargs.pop(key)  # Silently discard loguru-only keywords.

        # Attach one-shot opt(exception=...).
        if self._opt_exc_info is not None and "exc_info" not in std_kwargs:
            std_kwargs["exc_info"] = self._opt_exc_info
            self._opt_exc_info = None

        # Merge bound/call extras, supporting both extra={...} and logger.info("msg",k=v).
        merged_extra = dict(self._extra)
        user_extra = kwargs.pop("extra", None)
        if isinstance(user_extra, Mapping):
            merged_extra.update(user_extra)
        if kwargs:
            # Remaining kwargs become loguru-style extra fields.
            merged_extra.update(kwargs)

        if merged_extra:
            std_kwargs["extra"] = _redact_extra_mapping(merged_extra)

        # Skip adapter frames for caller filename/lineno.
        std_kwargs.setdefault("stacklevel", 2)

        resolved_logger.log(level, msg, *args, **std_kwargs)

    # -- Standard methods --
    def trace(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.DEBUG, msg, args, kwargs)

    def debug(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.DEBUG, msg, args, kwargs)

    def info(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.INFO, msg, args, kwargs)

    def success(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.INFO, msg, args, kwargs)

    def warning(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.WARNING, msg, args, kwargs)

    warn = warning

    def error(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.ERROR, msg, args, kwargs)

    def critical(self, msg: Any, *args, **kwargs) -> None:
        self._log(logging.CRITICAL, msg, args, kwargs)

    def exception(self, msg: Any, *args, **kwargs) -> None:
        kwargs.setdefault("exc_info", True)
        self._log(logging.ERROR, msg, args, kwargs)

    def log(self, level: Any, msg: Any, *args, **kwargs) -> None:
        self._log(_level_to_int(level), msg, args, kwargs)

    # -- Loguru compatibility --
    def bind(self, **extra: Any) -> "PluginLoggerAdapter":
        merged = dict(self._extra)
        merged.update(extra)
        return PluginLoggerAdapter(
            self._component,
            extra=merged,
            service_name=self._service_name,
        )

    def opt(self, *, exception: Any = None, depth: int = 0, lazy: bool = False,
            colors: bool = False, raw: bool = False, capture: bool = True) -> "PluginLoggerAdapter":
        # depth/lazy/colors/raw/capture have no stdlib effect; retain compatible signatures.
        # exception=True enables next-log exc_info; exception tuples pass through directly.
        return PluginLoggerAdapter(
            self._component,
            extra=self._extra,
            opt_exc_info=True if exception is True else exception if exception else None,
            service_name=self._service_name,
        )

    def add(self, *args, **kwargs) -> int:  # noqa: ARG002 — Loguru API compatibility.
        # Legacy logger.add sinks migrated to stdlib handlers;
        # this is a no-op returning a fake loguru-style sink ID.
        return 0

    def remove(self, *args, **kwargs) -> None:  # noqa: ARG002 — Loguru API compatibility.
        return None

    def configure(self, *args, **kwargs) -> None:  # noqa: ARG002 — Loguru API compatibility.
        return None

    def level(self, name: str) -> Any:
        no = _level_to_int(name)
        return type("Level", (), {"name": name, "no": no})

    def patch(self, *args, **kwargs) -> "PluginLoggerAdapter":  # noqa: ARG002
        return self

    def contextualize(self, *args, **kwargs):  # noqa: ARG002
        # Return no-op context managers.
        from contextlib import nullcontext
        return nullcontext()

    @property
    def extra(self) -> dict:
        return dict(self._extra)


# ──────────────────────────────────────────────────────────────────────────
# Public API.
# ──────────────────────────────────────────────────────────────────────────

def setup_logging(
    component: str = "main",  # noqa: ARG001 — Legacy signature; main logging owns persistence, components only name namespaces.
    level: Optional[Any] = None,  # noqa: ARG001 — Same rationale.
    force: bool = False,  # noqa: ARG001 — Same rationale.
) -> None:
    """Compatibility entrypoint; host startup owns persistence configuration.

    Component/force historically did not select independent sinks. Retain that
    contract without allowing SDK calls to take ownership of host handlers.
    """
    _ensure_sdk_logging()


def get_logger(component: str, *, service_name: str | None = None) -> PluginLoggerAdapter:
    """Get component-namespaced loggers.

    Resolve the current explicit host identity when used, so module-level
    adapters follow later child bootstrap without freezing the parent namespace.
    """
    safe = component.strip(".") or "plugin"
    return PluginLoggerAdapter(safe, service_name=service_name)


def configure_default_logger(level: str = "INFO") -> None:
    """Legacy explicit initialization; the level argument remains ignored."""
    _ensure_sdk_logging()


def intercept_standard_logging() -> None:
    """Compatibility no-op.

    Main logging already uses stdlib and needs no interception.
    """
    return None


def format_log_text(value: Any, max_len: Optional[int] = None, wrap: Optional[int] = None) -> str:
    """Format log text with truncation/wrapping.

    Args:
        value: Value to format.
        max_len: Maximum length from NEKO_PLUGIN_LOG_CONTENT_MAX, default 200.
        wrap: Width from NEKO_PLUGIN_LOG_WRAP, default 0 for no wrapping.
    """
    s = "" if value is None else str(value)

    if max_len is None:
        try:
            max_len = int(os.getenv("NEKO_PLUGIN_LOG_CONTENT_MAX", "200"))
        except (ValueError, TypeError):
            max_len = 200
    if max_len <= 0:
        max_len = 200

    truncated = False
    if len(s) > max_len:
        s = s[:max_len]
        truncated = True

    if wrap is None:
        try:
            wrap = int(os.getenv("NEKO_PLUGIN_LOG_WRAP", "0"))
        except (ValueError, TypeError):
            wrap = 0

    if wrap and wrap > 0:
        s = "\n".join(s[i:i + wrap] for i in range(0, len(s), wrap))

    if truncated:
        s = s + "...(truncated)"

    return s


_INFO_ONCE_KEYS: set[tuple[str, ...]] = set()
_INFO_ONCE_LOCK = threading.Lock()


def info_once(logger: PluginLoggerAdapter, key: tuple[str, ...], msg: Any, *args: Any) -> None:
    """Log at INFO the first time ``key`` is seen in this process, DEBUG afterwards.

    For notices that every plugin rescan (startup, each Market install or
    upgrade) would otherwise repeat verbatim: the first occurrence stays
    visible, the repeats remain available at DEBUG.
    """
    with _INFO_ONCE_LOCK:
        first = key not in _INFO_ONCE_KEYS
        if first:
            _INFO_ONCE_KEYS.add(key)
    if first:
        logger.info(msg, *args)
    else:
        logger.debug(msg, *args)


# Module default logger supports from plugin.logging_config import logger.
logger: PluginLoggerAdapter = get_logger("plugin")


# ──────────────────────────────────────────────────────────────────────────
# Exports.
# ──────────────────────────────────────────────────────────────────────────

__all__ = [
    "LogLevel",
    "LOG_LEVEL",
    "LOG_DIR",
    "LOG_MAX_SIZE",
    "LOG_RETENTION",
    "LOG_COMPRESSION",
    "logger",
    "get_logger",
    "setup_logging",
    "setup_tenant_plugin_logging",
    "close_tenant_plugin_logging",
    "plugin_log_service_scope",
    "configure_default_logger",
    "intercept_standard_logging",
    "format_log_text",
    "info_once",
    "PluginLoggerAdapter",
    # Legacy format constants for compatibility imports, unused by stdlib.
    "FORMAT_CONSOLE",
    "FORMAT_FILE",
    "FORMAT_CONSOLE_SIMPLE",
    "FORMAT_FILE_SIMPLE",
    "get_plugin_format_console",
    "get_plugin_format_file",
]
