"""Zero-heavy-dependency runtime settings readers for plugin child processes.

Importing ``plugin.settings`` pulls in ``utils.config_manager`` and heavy host
packages (``utils.tts.*``, ``config.*`` via config manager bootstrap, etc.).
Spawned plugin subprocesses only need a handful of environment-backed
transport/runtime knobs and plugin root paths at import time (note that child
logging setup in ``_setup_plugin_logger()`` still imports ``utils.logger_config``
separately at runtime).

Every reader here checks whether ``plugin.settings`` is already loaded in
``sys.modules`` first: in host processes and unit tests that monkeypatch
``plugin.settings``, patched attributes take immediate effect; in clean spawned
subprocess imports, values are resolved directly from environment variables and
lightweight storage-root helpers without importing ``plugin.settings`` or
``utils.config_manager``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TypeVar

_T = TypeVar("_T")

STARTUP_RESULT_REQ_ID = "__plugin_startup__"


def _get_bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in ("true", "1", "yes", "on")


def _get_int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except Exception:
        return default


def _get_float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except Exception:
        return default


def _loaded_setting(name: str, fallback: _T) -> _T:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, name):
        return getattr(settings_mod, name)
    return fallback


def get_event_queue_max() -> int:
    return int(
        _loaded_setting(
            "EVENT_QUEUE_MAX",
            _get_int_env("NEKO_EVENT_QUEUE_MAX", 1000),
        )
    )


def get_lifecycle_queue_max() -> int:
    return int(
        _loaded_setting(
            "LIFECYCLE_QUEUE_MAX",
            _get_int_env("NEKO_LIFECYCLE_QUEUE_MAX", 1000),
        )
    )


def get_message_queue_max() -> int:
    return int(
        _loaded_setting(
            "MESSAGE_QUEUE_MAX",
            _get_int_env("NEKO_MESSAGE_QUEUE_MAX", 1000),
        )
    )


def get_message_plane_store_maxlen() -> int:
    return int(
        _loaded_setting(
            "MESSAGE_PLANE_STORE_MAXLEN",
            _get_int_env("NEKO_MESSAGE_PLANE_STORE_MAXLEN", 20000),
        )
    )


def get_export_inline_binary_max_bytes() -> int:
    return int(
        _loaded_setting(
            "EXPORT_INLINE_BINARY_MAX_BYTES",
            _get_int_env("NEKO_EXPORT_INLINE_BINARY_MAX_BYTES", 256 * 1024),
        )
    )


def get_plugin_log_ctx_status_update() -> bool:
    return bool(
        _loaded_setting(
            "PLUGIN_LOG_CTX_STATUS_UPDATE",
            _get_bool_env("NEKO_PLUGIN_LOG_CTX_STATUS_UPDATE", True),
        )
    )


def get_plugin_log_sync_call_warnings() -> bool:
    return bool(
        _loaded_setting(
            "PLUGIN_LOG_SYNC_CALL_WARNINGS",
            _get_bool_env("NEKO_PLUGIN_LOG_SYNC_CALL_WARNINGS", True),
        )
    )


def get_sync_call_in_handler_policy() -> str:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, "SYNC_CALL_IN_HANDLER_POLICY"):
        return str(getattr(settings_mod, "SYNC_CALL_IN_HANDLER_POLICY"))
    policy = os.getenv("NEKO_PLUGIN_SYNC_CALL_POLICY", "warn").lower()
    return policy if policy in ("warn", "reject") else "warn"


def get_plugin_trigger_timeout() -> float:
    return float(
        _loaded_setting(
            "PLUGIN_TRIGGER_TIMEOUT",
            _get_float_env("NEKO_PLUGIN_TRIGGER_TIMEOUT", 10.0),
        )
    )


def get_queue_get_timeout() -> float:
    # Forked children and host-side tests may patch plugin.core.host.QUEUE_GET_TIMEOUT.
    host_mod = sys.modules.get("plugin.core.host")
    if host_mod is not None and hasattr(host_mod, "QUEUE_GET_TIMEOUT"):
        return float(getattr(host_mod, "QUEUE_GET_TIMEOUT"))
    return float(
        _loaded_setting(
            "QUEUE_GET_TIMEOUT",
            _get_float_env("NEKO_QUEUE_GET_TIMEOUT", 1.0),
        )
    )


def get_message_plane_payload_max_bytes() -> int:
    return int(
        _loaded_setting(
            "MESSAGE_PLANE_PAYLOAD_MAX_BYTES",
            _get_int_env("NEKO_MESSAGE_PLANE_PAYLOAD_MAX_BYTES", 512 * 1024),
        )
    )


def get_message_plane_validate_payload_bytes() -> bool:
    return bool(
        _loaded_setting(
            "MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES",
            _get_bool_env("NEKO_MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES", True),
        )
    )


def get_plugin_zmq_message_push_batch_size() -> int:
    return int(
        _loaded_setting(
            "PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE",
            max(1, _get_int_env("NEKO_PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE", 256)),
        )
    )


def get_plugin_zmq_message_push_flush_interval_ms() -> int:
    return int(
        _loaded_setting(
            "PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS",
            _get_int_env("NEKO_PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS", 5),
        )
    )


def get_plugin_zmq_control_uplink_max_bytes() -> int:
    default_cap = 4 * 1024 * 1024 + get_message_plane_payload_max_bytes() + 64 * 1024
    return int(
        _loaded_setting(
            "PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES",
            _get_int_env("NEKO_PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES", default_cap),
        )
    )


def get_message_plane_push_batcher_max_queue() -> int:
    return int(
        _loaded_setting(
            "MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE",
            max(1, _get_int_env("NEKO_MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE", 100000)),
        )
    )


def get_message_plane_push_batcher_reject_ratio() -> float:
    return float(
        _loaded_setting(
            "MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO",
            _get_float_env("NEKO_MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO", 0.9),
        )
    )


def get_message_plane_push_batcher_enqueue_timeout_seconds() -> float:
    return float(
        _loaded_setting(
            "MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS",
            _get_float_env("NEKO_MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS", 0.01),
        )
    )


def resolve_message_plane_rpc_endpoint() -> str:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, "resolve_message_plane_rpc_endpoint"):
        return str(settings_mod.resolve_message_plane_rpc_endpoint())
    return os.getenv(
        "NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT",
        os.getenv("NEKO_MESSAGE_PLANE_RPC", "tcp://127.0.0.1:38865"),
    )


def get_builtin_plugin_config_root() -> Path:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, "BUILTIN_PLUGIN_CONFIG_ROOT"):
        return Path(getattr(settings_mod, "BUILTIN_PLUGIN_CONFIG_ROOT"))
    return (Path(__file__).resolve().parents[1] / "plugins").resolve()


def get_user_plugin_exec_root() -> Path:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, "get_user_plugin_exec_root"):
        return Path(settings_mod.get_user_plugin_exec_root()).resolve(strict=False)
    custom_path = os.getenv("PLUGIN_CONFIG_ROOT")
    if custom_path:
        return Path(custom_path).expanduser().resolve(strict=False)
    from plugin.sdk.shared.core.base_runtime import resolve_runtime_data_root

    return (
        resolve_runtime_data_root() / ".neko-plugin-installations" / "plugins"
    ).resolve(strict=False)


def get_plugin_config_roots() -> tuple[Path, ...]:
    settings_mod = sys.modules.get("plugin.settings")
    if settings_mod is not None and hasattr(settings_mod, "PLUGIN_CONFIG_ROOTS"):
        return tuple(Path(p) for p in getattr(settings_mod, "PLUGIN_CONFIG_ROOTS"))

    builtin_root = get_builtin_plugin_config_root()
    user_root = get_user_plugin_exec_root()

    roots: list[Path] = []
    for root in (user_root, builtin_root):
        if root not in roots:
            roots.append(root)
    return tuple(roots)


__all__ = [
    "STARTUP_RESULT_REQ_ID",
    "get_builtin_plugin_config_root",
    "get_event_queue_max",
    "get_export_inline_binary_max_bytes",
    "get_lifecycle_queue_max",
    "get_message_plane_payload_max_bytes",
    "get_message_plane_push_batcher_enqueue_timeout_seconds",
    "get_message_plane_push_batcher_max_queue",
    "get_message_plane_push_batcher_reject_ratio",
    "get_message_plane_store_maxlen",
    "get_message_plane_validate_payload_bytes",
    "get_message_queue_max",
    "get_plugin_config_roots",
    "get_plugin_log_ctx_status_update",
    "get_plugin_log_sync_call_warnings",
    "get_plugin_trigger_timeout",
    "get_plugin_zmq_control_uplink_max_bytes",
    "get_plugin_zmq_message_push_batch_size",
    "get_plugin_zmq_message_push_flush_interval_ms",
    "get_queue_get_timeout",
    "get_sync_call_in_handler_policy",
    "get_user_plugin_exec_root",
    "resolve_message_plane_rpc_endpoint",
]
