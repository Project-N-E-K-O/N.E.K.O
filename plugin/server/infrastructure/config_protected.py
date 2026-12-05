from __future__ import annotations

from collections.abc import Mapping

from plugin.server.infrastructure.error_mapping import http_exception

# Top-level sections that belong solely to the installed manifest plugin.toml
# and must never be persisted in or trusted from state_dir/config/plugin.toml.
# Note: [plugin_runtime] is intentionally NOT in this set because timeout,
# startup_failure, and priority remain user-editable in runtime config.
MANIFEST_ONLY_TOP_LEVEL_SECTIONS: frozenset[str] = frozenset({"plugin", "permissions"})


def strip_manifest_only_sections(config: Mapping[str, object]) -> dict[str, object]:
    """Return a shallow copy of *config* without manifest-only top-level sections."""
    return {
        key: value
        for key, value in config.items()
        if isinstance(key, str) and key not in MANIFEST_ONLY_TOP_LEVEL_SECTIONS
    }


def _get_plugin_field(config: Mapping[str, object], key: str) -> object:
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, Mapping):
        return None
    return plugin_section.get(key)


def validate_protected_fields_unchanged(
    *,
    manifest_config: Mapping[str, object] | None = None,
    current_config: Mapping[str, object] | None = None,
    new_config: Mapping[str, object],
) -> None:
    authority = manifest_config if manifest_config is not None else (current_config or {})
    authority_id = _get_plugin_field(authority, "id")
    authority_entry = _get_plugin_field(authority, "entry")
    new_id = _get_plugin_field(new_config, "id")
    new_entry = _get_plugin_field(new_config, "entry")

    if new_id is not None and authority_id is not None and new_id != authority_id:
        raise http_exception(
            status_code=400,
            detail="Cannot modify critical field 'plugin.id'. This field is protected.",
        )
    if new_entry is not None and authority_entry is not None and new_entry != authority_entry:
        raise http_exception(
            status_code=400,
            detail="Cannot modify critical field 'plugin.entry'. This field is protected.",
        )


__all__ = [
    "MANIFEST_ONLY_TOP_LEVEL_SECTIONS",
    "strip_manifest_only_sections",
    "validate_protected_fields_unchanged",
]
