from __future__ import annotations

from pathlib import Path

from .models import PluginSource
from .toml_utils import load_toml, optional_string, require_string, require_table


def load_plugin_source(plugin_dir: str | Path) -> PluginSource:
    plugin_dir = Path(plugin_dir).expanduser().resolve()
    if not plugin_dir.is_dir():
        raise FileNotFoundError(
            f"plugin directory not found: {plugin_dir}\n"
            f"Make sure the path points to an existing plugin directory that "
            f"contains a plugin.toml file."
        )

    plugin_toml_path = plugin_dir / "plugin.toml"
    if not plugin_toml_path.is_file():
        raise FileNotFoundError(
            f"plugin.toml not found in '{plugin_dir}'.\n"
            f"Every neko plugin directory must contain a plugin.toml file that "
            f"declares the plugin id, name, version, and other metadata. "
            f"See https://project-neko.online/plugins/plugin-toml for the keys."
        )

    plugin_toml = load_toml(plugin_toml_path)

    plugin_table = require_table(plugin_toml, "plugin", plugin_toml_path)
    plugin_id = require_string(plugin_table, "id", plugin_toml_path)
    name = optional_string(plugin_table, "name") or plugin_id
    version = optional_string(plugin_table, "version") or "0.1.0"
    package_type = optional_string(plugin_table, "type") or "plugin"

    pyproject_toml_path = plugin_dir / "pyproject.toml"
    pyproject_toml: dict[str, object] | None = None
    resolved_pyproject_path: Path | None = None
    if pyproject_toml_path.is_file():
        pyproject_toml = load_toml(pyproject_toml_path)
        resolved_pyproject_path = pyproject_toml_path

    config_example_path = plugin_dir / "config.example.toml"
    config_example_toml: dict[str, object] | None = None
    resolved_config_example_path: Path | None = None
    if config_example_path.is_file():
        config_example_toml = load_toml(config_example_path)
        resolved_config_example_path = config_example_path

    return PluginSource(
        plugin_dir=plugin_dir,
        plugin_toml_path=plugin_toml_path,
        pyproject_toml_path=resolved_pyproject_path,
        config_example_path=resolved_config_example_path,
        plugin_id=plugin_id,
        name=name,
        version=version,
        package_type=package_type,
        plugin_toml=plugin_toml,
        pyproject_toml=pyproject_toml,
        config_example_toml=config_example_toml,
    )


def extract_runtime_config(source: PluginSource) -> dict[str, object]:
    value = source.runtime_config_defaults.get(source.plugin_id)
    return value if isinstance(value, dict) else {}
