"""Guard tests for slimmed plugin child-process imports and host facade compatibility."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.plugin_unit


def _isolated_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("NEKO_PLUGIN_VENDOR_KEY", None)
    env.pop("PLUGIN_CONFIG_ROOT", None)
    env["NEKO_STORAGE_SELECTED_ROOT"] = str(tmp_path)
    env["NEKO_STORAGE_ANCHOR_ROOT"] = str(tmp_path)
    env["NEKO_DISABLE_TELEMETRY"] = "1"
    if extra:
        env.update(extra)
    return env


def test_child_runner_import_excludes_host_only_heavy_modules(tmp_path: Path) -> None:
    """Spawned plugin subprocesses must not pull host/web/config_manager stacks."""
    manifest = tmp_path / "demo_plugin" / "plugin.toml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        '[plugin]\nid = "demo_plugin"\nname = "Demo"\nversion = "0.1.0"\n'
        'entry = "plugins.demo_plugin:DemoPlugin"\n',
        encoding="utf-8",
    )

    probe = """
import json, sys
from pathlib import Path

import plugin.core.child_runner  # noqa: F401
from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

assert (
    plugin.core.child_runner.resolve_child_plugin_external_vendor_dir(
        Path(sys.argv[1]),
        plugin_id="demo_plugin",
    )
    is None
)
resolved = resolve_plugin_config_from_path(
    "demo_plugin",
    config_path=Path(sys.argv[1]),
    validate_schema=False,
)
assert isinstance(resolved.get("effective_config"), dict)

forbidden_prefixes = (
    "fastapi",
    "starlette",
    "uvicorn",
    "utils.config_manager",
    "utils.tts",
    "plugin.core.host",
    "plugin.core.communication",
    "plugin.core.model_gateway_access",
    "plugin.core.service_proxy_registry",
    "plugin.core.ui_manifest",
    "plugin._types.models",
    "plugin.settings",
    "plugin.server.config_schema",
    "plugin.server.application.plugins.code_catalog",
    "plugin.config.schema",
)
loaded_forbidden = sorted(
    name
    for name in sys.modules
    if any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden_prefixes)
)
print(json.dumps({"loaded_forbidden": loaded_forbidden}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(manifest)],
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["loaded_forbidden"] == []


def test_host_facade_reexports_child_runner_identity_and_target_module() -> None:
    """``plugin.core.host`` keeps facade identity while spawn targets ``child_runner``."""
    from plugin.core import child_runner, child_settings, communication, host, json_sanitize, ui_manifest

    assert host._plugin_process_runner is child_runner._plugin_process_runner
    assert host._plugin_process_runner.__module__ == "plugin.core.child_runner"
    assert host.STARTUP_RESULT_REQ_ID == child_settings.STARTUP_RESULT_REQ_ID
    assert communication.STARTUP_RESULT_REQ_ID == child_settings.STARTUP_RESULT_REQ_ID
    assert ui_manifest.sanitize_json_value is json_sanitize.sanitize_json_value

    for symbol in (
        "_setup_plugin_logger",
        "_import_plugin_module",
        "evict_cached_plugin_modules",
        "_initial_entry_tables",
        "_collect_entry_tables",
        "_persist_plugin_state",
        "_resolve_persist_mode",
        "_handle_config_update_command",
        "_resolve_cancel_run_id",
        "_resolve_trigger_task_key",
        "_install_system_audit",
        "_close_system_audit",
        "resolve_child_plugin_external_vendor_dir",
    ):
        assert getattr(host, symbol) is getattr(child_runner, symbol), f"identity mismatch for {symbol}"


def test_child_settings_honors_loaded_plugin_settings_and_host_queue_timeout_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``plugin.settings`` or ``plugin.core.host`` is loaded, monkeypatches win."""
    import plugin.settings as plugin_settings
    from plugin.core import child_settings, host as host_module

    monkeypatch.setattr(plugin_settings, "PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE", 7)
    monkeypatch.setattr(plugin_settings, "MESSAGE_PLANE_PAYLOAD_MAX_BYTES", 123456)
    monkeypatch.setattr(plugin_settings, "PLUGIN_TRIGGER_TIMEOUT", 42.5)
    monkeypatch.setattr(host_module, "QUEUE_GET_TIMEOUT", 0.125)

    assert child_settings.get_plugin_zmq_message_push_batch_size() == 7
    assert child_settings.get_message_plane_payload_max_bytes() == 123456
    assert child_settings.get_plugin_trigger_timeout() == 42.5
    assert child_settings.get_queue_get_timeout() == 0.125


def test_child_settings_reads_env_without_importing_plugin_settings(tmp_path: Path) -> None:
    """Clean subprocess reads env knobs directly without loading ``plugin.settings``."""
    custom_root = tmp_path / "custom_plugins"
    custom_root.mkdir()
    probe = """
import json, sys
from plugin.core import child_settings

result = {
    "batch_size": child_settings.get_plugin_zmq_message_push_batch_size(),
    "queue_timeout": child_settings.get_queue_get_timeout(),
    "trigger_timeout": child_settings.get_plugin_trigger_timeout(),
    "roots": [str(p) for p in child_settings.get_plugin_config_roots()],
    "has_settings": "plugin.settings" in sys.modules,
    "has_config_manager": "utils.config_manager" in sys.modules,
}
print(json.dumps(result))
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        env=_isolated_env(
            tmp_path,
            {
                "NEKO_PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE": "0",
                "NEKO_QUEUE_GET_TIMEOUT": "0.25",
                "NEKO_PLUGIN_TRIGGER_TIMEOUT": "17.5",
                "PLUGIN_CONFIG_ROOT": str(custom_root),
            },
        ),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["batch_size"] == 1
    assert payload["queue_timeout"] == 0.25
    assert payload["trigger_timeout"] == 17.5
    assert str(custom_root.resolve()) in payload["roots"]
    assert payload["has_settings"] is False
    assert payload["has_config_manager"] is False


def test_config_paths_ensure_runtime_config_avoids_settings_and_host_import(tmp_path: Path) -> None:
    """``ensure_plugin_runtime_config`` with an explicit manifest avoids settings/host stacks."""
    manifest = tmp_path / "pkg" / "plugin.toml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('[plugin]\nid = "pkg"\n', encoding="utf-8")

    probe = """
import json, sys
from pathlib import Path
from plugin.server.infrastructure import config_paths

runtime_path = config_paths.ensure_plugin_runtime_config("pkg", manifest_path=Path(sys.argv[1]))
print(json.dumps({
    "exists": runtime_path.is_file(),
    "has_settings": "plugin.settings" in sys.modules,
    "has_config_manager": "utils.config_manager" in sys.modules,
    "has_host": "plugin.core.host" in sys.modules,
    "has_config_schema": "plugin.server.config_schema" in sys.modules,
}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(manifest)],
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload == {
        "exists": True,
        "has_settings": False,
        "has_config_manager": False,
        "has_host": False,
        "has_config_schema": False,
    }


def test_child_settings_defaults_match_plugin_settings(tmp_path: Path) -> None:
    """Keep env-backed defaults in ``child_settings`` locked to ``plugin.settings``."""
    cleared_env_vars = (
        "NEKO_EVENT_QUEUE_MAX",
        "NEKO_LIFECYCLE_QUEUE_MAX",
        "NEKO_MESSAGE_QUEUE_MAX",
        "NEKO_MESSAGE_PLANE_STORE_MAXLEN",
        "NEKO_EXPORT_INLINE_BINARY_MAX_BYTES",
        "NEKO_PLUGIN_LOG_CTX_STATUS_UPDATE",
        "NEKO_PLUGIN_LOG_SYNC_CALL_WARNINGS",
        "NEKO_PLUGIN_SYNC_CALL_POLICY",
        "NEKO_PLUGIN_TRIGGER_TIMEOUT",
        "NEKO_QUEUE_GET_TIMEOUT",
        "NEKO_MESSAGE_PLANE_PAYLOAD_MAX_BYTES",
        "NEKO_MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES",
        "NEKO_PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE",
        "NEKO_PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS",
        "NEKO_PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES",
        "NEKO_MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE",
        "NEKO_MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO",
        "NEKO_MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS",
        "NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT",
        "NEKO_MESSAGE_PLANE_RPC",
    )
    env = _isolated_env(tmp_path)
    for var in cleared_env_vars:
        env.pop(var, None)

    child_probe = """
import json, sys
from plugin.core import child_settings

assert "plugin.settings" not in sys.modules
print(json.dumps({
    "EVENT_QUEUE_MAX": child_settings.get_event_queue_max(),
    "LIFECYCLE_QUEUE_MAX": child_settings.get_lifecycle_queue_max(),
    "MESSAGE_QUEUE_MAX": child_settings.get_message_queue_max(),
    "MESSAGE_PLANE_STORE_MAXLEN": child_settings.get_message_plane_store_maxlen(),
    "EXPORT_INLINE_BINARY_MAX_BYTES": child_settings.get_export_inline_binary_max_bytes(),
    "PLUGIN_LOG_CTX_STATUS_UPDATE": child_settings.get_plugin_log_ctx_status_update(),
    "PLUGIN_LOG_SYNC_CALL_WARNINGS": child_settings.get_plugin_log_sync_call_warnings(),
    "SYNC_CALL_IN_HANDLER_POLICY": child_settings.get_sync_call_in_handler_policy(),
    "PLUGIN_TRIGGER_TIMEOUT": child_settings.get_plugin_trigger_timeout(),
    "QUEUE_GET_TIMEOUT": child_settings.get_queue_get_timeout(),
    "MESSAGE_PLANE_PAYLOAD_MAX_BYTES": child_settings.get_message_plane_payload_max_bytes(),
    "MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES": child_settings.get_message_plane_validate_payload_bytes(),
    "PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE": child_settings.get_plugin_zmq_message_push_batch_size(),
    "PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS": child_settings.get_plugin_zmq_message_push_flush_interval_ms(),
    "PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES": child_settings.get_plugin_zmq_control_uplink_max_bytes(),
    "MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE": child_settings.get_message_plane_push_batcher_max_queue(),
    "MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO": child_settings.get_message_plane_push_batcher_reject_ratio(),
    "MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS": child_settings.get_message_plane_push_batcher_enqueue_timeout_seconds(),
    "RPC_ENDPOINT": child_settings.resolve_message_plane_rpc_endpoint(),
    "BUILTIN_PLUGIN_CONFIG_ROOT": str(child_settings.get_builtin_plugin_config_root()),
    "USER_PLUGIN_EXEC_ROOT": str(child_settings.get_user_plugin_exec_root()),
    "PLUGIN_CONFIG_ROOTS": [str(p) for p in child_settings.get_plugin_config_roots()],
}))
"""
    host_probe = """
import json
import plugin.settings as s

print(json.dumps({
    "EVENT_QUEUE_MAX": s.EVENT_QUEUE_MAX,
    "LIFECYCLE_QUEUE_MAX": s.LIFECYCLE_QUEUE_MAX,
    "MESSAGE_QUEUE_MAX": s.MESSAGE_QUEUE_MAX,
    "MESSAGE_PLANE_STORE_MAXLEN": s.MESSAGE_PLANE_STORE_MAXLEN,
    "EXPORT_INLINE_BINARY_MAX_BYTES": s.EXPORT_INLINE_BINARY_MAX_BYTES,
    "PLUGIN_LOG_CTX_STATUS_UPDATE": s.PLUGIN_LOG_CTX_STATUS_UPDATE,
    "PLUGIN_LOG_SYNC_CALL_WARNINGS": s.PLUGIN_LOG_SYNC_CALL_WARNINGS,
    "SYNC_CALL_IN_HANDLER_POLICY": s.SYNC_CALL_IN_HANDLER_POLICY,
    "PLUGIN_TRIGGER_TIMEOUT": s.PLUGIN_TRIGGER_TIMEOUT,
    "QUEUE_GET_TIMEOUT": s.QUEUE_GET_TIMEOUT,
    "MESSAGE_PLANE_PAYLOAD_MAX_BYTES": s.MESSAGE_PLANE_PAYLOAD_MAX_BYTES,
    "MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES": s.MESSAGE_PLANE_VALIDATE_PAYLOAD_BYTES,
    "PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE": s.PLUGIN_ZMQ_MESSAGE_PUSH_BATCH_SIZE,
    "PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS": s.PLUGIN_ZMQ_MESSAGE_PUSH_FLUSH_INTERVAL_MS,
    "PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES": s.PLUGIN_ZMQ_CONTROL_UPLINK_MAX_BYTES,
    "MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE": s.MESSAGE_PLANE_PUSH_BATCHER_MAX_QUEUE,
    "MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO": s.MESSAGE_PLANE_PUSH_BATCHER_REJECT_RATIO,
    "MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS": s.MESSAGE_PLANE_PUSH_BATCHER_ENQUEUE_TIMEOUT_SECONDS,
    "RPC_ENDPOINT": s.resolve_message_plane_rpc_endpoint(),
    "BUILTIN_PLUGIN_CONFIG_ROOT": str(s.BUILTIN_PLUGIN_CONFIG_ROOT),
    "USER_PLUGIN_EXEC_ROOT": str(s.USER_PLUGIN_EXEC_ROOT),
    "PLUGIN_CONFIG_ROOTS": [str(p) for p in s.PLUGIN_CONFIG_ROOTS],
}))
"""
    child_cp = subprocess.run(
        [sys.executable, "-c", child_probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    host_cp = subprocess.run(
        [sys.executable, "-c", host_probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    child_defaults = json.loads(child_cp.stdout.strip().splitlines()[-1])
    host_defaults = json.loads(host_cp.stdout.strip().splitlines()[-1])
    assert child_defaults == host_defaults


def test_config_update_dispatch_honors_host_facade_monkeypatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Monkeypatching ``host._handle_config_update_command`` intercepts runner dispatch."""
    import asyncio

    from plugin.core import child_runner, host as host_module

    seen: list[dict[str, object]] = []

    async def _fake_handler(**kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(host_module, "_handle_config_update_command", _fake_handler)
    asyncio.run(child_runner._call_handle_config_update_command(plugin_id="demo", msg={"type": "CONFIG_UPDATE"}))
    assert seen == [{"plugin_id": "demo", "msg": {"type": "CONFIG_UPDATE"}}]
