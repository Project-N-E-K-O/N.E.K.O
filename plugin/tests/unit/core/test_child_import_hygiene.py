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
