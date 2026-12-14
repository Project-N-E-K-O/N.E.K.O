from __future__ import annotations

import asyncio
import json
import dataclasses
from collections.abc import Mapping
from types import MappingProxyType

from plugin._types.entry_metadata import ENTRY_PROJECTION_SHAPED_FIELDS, unhandled_entry_contract_fields
from plugin.core.state import state
from plugin.core.status import status_manager
from plugin.logging_config import get_logger
from plugin.sdk.shared.i18n import load_plugin_i18n_from_meta, resolve_i18n_refs
from plugin.server.application.install_source import (
    LockEntry,
    SourceDetailImported,
    SourceDetailMarket,
    _DEFAULT_INSTALL_SOURCE,
    get_install_source_manager,
)
from plugin.server.application.plugins.consent_service import consent_summary
from plugin.server.application.plugins.project_sources import (
    development_project_ids,
    meta_in_development,
    project_source_dir,
)
from plugin.server.application.plugins.ui_query_service import _build_plugin_list_actions_from_meta
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.autostart_approvals import get_autostart_pending_snapshot
from plugin.utils.time_utils import now_iso

logger = get_logger("server.application.plugins.query")

_PLUGIN_CARD_I18N_KEYS = {"plugin.name", "plugin.description", "plugin.short_description"}

# Development state when no workbench project is registered (the store is not read).
_NO_PROJECTS: Mapping[str, bool] = MappingProxyType({})


class _PluginRegistryUnavailableError(RuntimeError):
    """The registry snapshot could not be read within its lock timeout."""


def _normalize_mapping(
    raw: Mapping[object, object],
    *,
    context: str,
) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ServerDomainError(
                code="INVALID_DATA_SHAPE",
                message=f"{context} contains non-string key",
                status_code=500,
                details={"key_type": type(key).__name__},
            )
        normalized[key] = value
    return normalized


def _normalize_plugin_entries(raw_items: list[object]) -> list[dict[str, object]]:
    normalized_items: list[dict[str, object]] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, Mapping):
            raise ServerDomainError(
                code="INVALID_DATA_SHAPE",
                message="plugin list item is not an object",
                status_code=500,
                details={"index": index, "item_type": type(item).__name__},
            )
        normalized_items.append(_normalize_mapping(item, context=f"plugin_list[{index}]"))
    return normalized_items


def _serialize_install_source_detail(entry: LockEntry) -> dict[str, object] | None:
    detail = entry.source_detail
    if isinstance(detail, (SourceDetailImported, SourceDetailMarket)):
        return dataclasses.asdict(detail)
    return None


def _install_source_api_view(entry: LockEntry | None) -> dict[str, object | None]:
    if entry is None or entry.removed:
        return dict(_DEFAULT_INSTALL_SOURCE)
    return {
        "source": entry.channel,
        "reason": entry.reason,
        "installed_at": entry.installed_at,
        "source_detail": _serialize_install_source_detail(entry),
    }


def _install_source_index() -> tuple[
    dict[str, LockEntry],
    dict[str, LockEntry],
]:
    mgr = get_install_source_manager()
    if mgr is None:
        return {}, {}
    snapshot = mgr.snapshot()
    by_plugin_id: dict[str, LockEntry] = {}
    by_directory_name: dict[str, LockEntry] = {}
    for entry in snapshot.entries:
        if entry.removed:
            continue
        by_directory_name[entry.directory_name] = entry
        if entry.plugin_id:
            by_plugin_id[entry.plugin_id] = entry
    return by_plugin_id, by_directory_name


def _attach_install_source(
    plugin_info: dict[str, object],
    *,
    plugin_id: str,
    by_plugin_id: Mapping[str, LockEntry],
    by_directory_name: Mapping[str, LockEntry],
) -> None:
    entry = by_plugin_id.get(plugin_id) or by_directory_name.get(plugin_id)
    plugin_info["install_source"] = _install_source_api_view(entry)


def _normalize_string_list(raw_value: object) -> list[str]:
    if not isinstance(raw_value, list):
        return []
    fields: list[str] = []
    seen: set[str] = set()
    for item in raw_value:
        if not isinstance(item, str):
            continue
        field_name = item.strip()
        if not field_name or field_name in seen:
            continue
        seen.add(field_name)
        fields.append(field_name)
    return fields


def _extract_llm_result_fields(raw_value: object, *, raw_schema: object = None) -> list[str]:
    fields = _normalize_string_list(raw_value)
    if isinstance(raw_value, list):
        return fields
    if isinstance(raw_schema, Mapping):
        properties_obj = raw_schema.get("properties")
        if isinstance(properties_obj, Mapping):
            return [
                key_obj
                for key_obj in properties_obj.keys()
                if isinstance(key_obj, str) and key_obj.strip()
            ]
    return []


def _to_bool(value: object, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def _resolve_plugin_status(
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    running_plugin_ids: set[str],
    autostart_pending_ids: frozenset[str] | None = None,
    autostart_store_readable: bool = True,
    denied_ids: frozenset[str] | None = None,
    policy_snapshot: Any | None = None,
) -> str:
    runtime_source_missing_obj = plugin_meta.get("runtime_source_missing")
    if runtime_source_missing_obj is True:
        return "source_missing"

    runtime_load_state_obj = plugin_meta.get("runtime_load_state")
    if isinstance(runtime_load_state_obj, str) and runtime_load_state_obj == "failed":
        if plugin_meta.get("runtime_load_error_type") == "PythonDependenciesPending":
            # Not broken: starting it offers to install them from its uv.lock.
            return "dependencies_pending"
        return "load_failed"

    if plugin_id in running_plugin_ids:
        return "running"

    from plugin.server.application.runtime.lazy_activation_service import (
        get_lazy_activation_service,
    )

    if get_lazy_activation_service().is_standby_for_meta(
        plugin_id,
        plugin_meta,
        running_plugin_ids=running_plugin_ids,
        autostart_pending_ids=autostart_pending_ids,
        autostart_store_readable=autostart_store_readable,
        denied_ids=denied_ids,
        policy_snapshot=policy_snapshot,
    ):
        return "standby"
    return "stopped"


def _resolve_default_locale() -> str:
    try:
        from utils.language_utils import get_global_language_full
        return str(get_global_language_full() or "en")
    except Exception:
        return "en"


def _plugin_card_i18n_payload(
    plugin_meta: Mapping[str, object],
    plugin_i18n: object,
) -> dict[str, object]:
    raw_config = plugin_meta.get("i18n")
    config = dict(raw_config) if isinstance(raw_config, Mapping) else {}
    messages = getattr(plugin_i18n, "messages", {})
    card_messages: dict[str, dict[str, str]] = {}
    if isinstance(messages, Mapping):
        for locale, bundle in messages.items():
            if not isinstance(locale, str) or not isinstance(bundle, Mapping):
                continue
            selected = {
                key: value
                for key, value in bundle.items()
                if isinstance(key, str)
                and key in _PLUGIN_CARD_I18N_KEYS
                and isinstance(value, str)
            }
            if selected:
                card_messages[locale] = selected

    config["messages"] = card_messages
    return config


def _resolve_plugin_display_fields(
    plugin_info: dict[str, object],
    plugin_i18n: object,
    *,
    locale: str,
) -> None:
    missing = "\0__missing_plugin_display_i18n__"
    name_fallback = plugin_info.get("name")
    description_fallback = plugin_info.get("description")
    short_description_fallback = plugin_info.get("short_description")
    name_default = name_fallback if isinstance(name_fallback, str) and name_fallback else str(plugin_info.get("id") or "")
    plugin_info["name"] = plugin_i18n.t(
        "plugin.name",
        locale=locale,
        default=name_default,
    )
    description = plugin_i18n.t(
        "plugin.description",
        locale=locale,
        default=description_fallback if isinstance(description_fallback, str) and description_fallback else missing,
    )
    if description != missing:
        plugin_info["description"] = description
    elif isinstance(description_fallback, str):
        plugin_info["description"] = description_fallback
    short_description = plugin_i18n.t(
        "plugin.short_description",
        locale=locale,
        default=short_description_fallback if isinstance(short_description_fallback, str) and short_description_fallback else missing,
    )
    if short_description != missing:
        plugin_info["short_description"] = short_description
    elif isinstance(short_description_fallback, str):
        plugin_info["short_description"] = short_description_fallback


def _build_entries_from_handlers(
    *,
    plugin_id: str,
    handlers_snapshot: Mapping[object, object],
    plugin_meta: Mapping[str, object] | None = None,
    locale: str | None = None,
) -> tuple[list[dict[str, object]], set[tuple[str, str]]]:
    entries: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    prefix_dot = f"{plugin_id}."
    prefix_colon = f"{plugin_id}:plugin_entry:"

    for event_key_obj, handler_obj in handlers_snapshot.items():
        if not isinstance(event_key_obj, str):
            continue
        if not (event_key_obj.startswith(prefix_dot) or event_key_obj.startswith(prefix_colon)):
            continue

        meta = getattr(handler_obj, "meta", None)
        event_type_obj = getattr(meta, "event_type", None)
        if event_type_obj != "plugin_entry":
            continue

        raw_entry_id = getattr(meta, "id", None)
        entry_id = raw_entry_id if isinstance(raw_entry_id, str) and raw_entry_id else event_key_obj
        dedup_key = ("plugin_entry", entry_id)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        raw_input_schema = getattr(meta, "input_schema", {})
        input_schema: dict[str, object]
        if isinstance(raw_input_schema, Mapping):
            input_schema = _normalize_mapping(raw_input_schema, context=f"plugin_entry[{entry_id}].input_schema")
        else:
            input_schema = {}
        raw_metadata = getattr(meta, "metadata", {})
        metadata: dict[str, object]
        if isinstance(raw_metadata, Mapping):
            metadata = _normalize_mapping(raw_metadata, context=f"plugin_entry[{entry_id}].metadata")
        else:
            metadata = {}
        raw_llm_result_schema = getattr(meta, "llm_result_schema", {})
        llm_result_schema: dict[str, object]
        if isinstance(raw_llm_result_schema, Mapping):
            llm_result_schema = _normalize_mapping(
                raw_llm_result_schema,
                context=f"plugin_entry[{entry_id}].llm_result_schema",
            )
        else:
            llm_result_schema = {}
        llm_result_fields = _extract_llm_result_fields(
            getattr(meta, "llm_result_fields", None),
            raw_schema=raw_llm_result_schema,
        )

        name_obj = getattr(meta, "name", "")
        description_obj = getattr(meta, "description", "")
        return_message_obj = getattr(meta, "return_message", "")

        entry_dict: dict[str, object] = {
            "id": entry_id,
            "name": name_obj if isinstance(name_obj, (str, Mapping)) else "",
            "description": description_obj if isinstance(description_obj, (str, Mapping)) else "",
            "event_key": event_key_obj,
            "timeout": getattr(meta, "timeout", None),
            "input_schema": input_schema,
            "return_message": return_message_obj if isinstance(return_message_obj, (str, Mapping)) else "",
            "llm_result_fields": llm_result_fields,
            "llm_result_schema": llm_result_schema,
            "metadata": metadata,
        }

        # Pass llm_result_fields to runtime entries for agent_server._lookup_llm_result_fields.
        meta_dict = getattr(meta, "metadata", None)
        if isinstance(meta_dict, dict) and "llm_result_fields" in meta_dict:
            entry_dict["llm_result_fields"] = meta_dict["llm_result_fields"]
        _carry_contract_fields(entry_dict, meta, context=f"plugin_entry[{entry_id}]")

        # Intentionally do not resolve i18n here: the sole caller (_list_plugins_payload), after receiving
        # entries, resolves each entry again with its own plugin_i18n and the same locale.
        # Resolving inside the loop reloads the entire language package per entry:
        # 302 entries measured 554 ms, of which 545 ms was redundant.
        entries.append(entry_dict)

    return entries, seen


def _carry_contract_fields(entry_dict: dict[str, object], source: object, *, context: str) -> None:
    for name, value in unhandled_entry_contract_fields(source, ENTRY_PROJECTION_SHAPED_FIELDS).items():
        if isinstance(value, Mapping):
            try:
                # The listing is a JSONResponse (allow_nan=False): a field it
                # cannot encode (non-string keys, cycles, NaN) drops only
                # itself instead of failing the whole plugin list.
                json.dumps(value, allow_nan=False)
                value = _normalize_mapping(value, context=f"{context}.{name}")
            except (TypeError, ValueError, RecursionError, ServerDomainError):
                logger.warning("dropping malformed entry field: {}.{}", context, name)
                continue
        entry_dict[name] = value


def _index_plugin_entry_handlers(
    handlers_snapshot: Mapping[object, object],
) -> dict[str, dict[str, object]]:
    """Group plugin-entry handlers by plugin id for one list request.

    ``_build_entries_from_handlers`` historically received the complete
    handler snapshot for every plugin.  With P plugins and H handlers that
    made the read-only listing path do P*H prefix checks.  The event-key
    contract already carries the owning plugin id, so index the snapshot once
    and pass only each plugin's bucket to the existing serializer.  This keeps
    all metadata normalization and ordering in the old code path.

    A dotted plugin id is ambiguous in the legacy ``plugin.entry`` spelling.
    The caller therefore keeps the original snapshot for dotted ids and uses
    the index only for the unambiguous identifier shape.
    """
    indexed: dict[str, dict[str, object]] = {}
    for event_key_obj, handler_obj in handlers_snapshot.items():
        if not isinstance(event_key_obj, str):
            continue

        plugin_id: str | None = None
        if ":" in event_key_obj:
            plugin_id = event_key_obj.split(":", 1)[0] or None
        elif "." in event_key_obj:
            plugin_id = event_key_obj.split(".", 1)[0] or None

        if plugin_id is None:
            continue
        meta = getattr(handler_obj, "meta", None)
        if getattr(meta, "event_type", None) != "plugin_entry":
            continue
        indexed.setdefault(plugin_id, {})[event_key_obj] = handler_obj
    return indexed


def _append_entries_from_preview(
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    entries: list[dict[str, object]],
    seen: set[tuple[str, str]],
) -> None:
    preview_obj = plugin_meta.get("entries_preview")
    if not isinstance(preview_obj, list):
        return

    for index, preview_item in enumerate(preview_obj):
        if not isinstance(preview_item, Mapping):
            continue
        normalized_preview = _normalize_mapping(
            preview_item,
            context=f"plugins[{plugin_id}].entries_preview[{index}]",
        )

        entry_id_obj = normalized_preview.get("id")
        if not isinstance(entry_id_obj, str) or not entry_id_obj:
            continue

        dedup_key = ("plugin_entry", entry_id_obj)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        input_schema_obj = normalized_preview.get("input_schema")
        input_schema: dict[str, object]
        if isinstance(input_schema_obj, Mapping):
            input_schema = _normalize_mapping(
                input_schema_obj,
                context=f"plugins[{plugin_id}].entries_preview[{index}].input_schema",
            )
        else:
            input_schema = {}
        metadata_obj = normalized_preview.get("metadata")
        metadata: dict[str, object]
        if isinstance(metadata_obj, Mapping):
            metadata = _normalize_mapping(
                metadata_obj,
                context=f"plugins[{plugin_id}].entries_preview[{index}].metadata",
            )
        else:
            metadata = {}
        llm_result_schema_obj = normalized_preview.get("llm_result_schema")
        llm_result_schema: dict[str, object]
        if isinstance(llm_result_schema_obj, Mapping):
            llm_result_schema = _normalize_mapping(
                llm_result_schema_obj,
                context=f"plugins[{plugin_id}].entries_preview[{index}].llm_result_schema",
            )
        else:
            llm_result_schema = {}
        llm_result_fields = _extract_llm_result_fields(
            normalized_preview.get("llm_result_fields"),
            raw_schema=llm_result_schema_obj,
        )

        event_key_obj = normalized_preview.get("event_key")
        return_message_obj = normalized_preview.get("return_message")
        name_obj = normalized_preview.get("name")
        description_obj = normalized_preview.get("description")

        entry_dict: dict[str, object] = {
            "id": entry_id_obj,
            "name": name_obj if isinstance(name_obj, (str, Mapping)) else "",
            "description": description_obj if isinstance(description_obj, (str, Mapping)) else "",
            "event_key": event_key_obj if isinstance(event_key_obj, str) and event_key_obj else f"{plugin_id}.{entry_id_obj}",
            "timeout": normalized_preview.get("timeout"),
            "input_schema": input_schema,
            "return_message": return_message_obj if isinstance(return_message_obj, (str, Mapping)) else "",
            "llm_result_fields": llm_result_fields,
            "llm_result_schema": llm_result_schema,
            "metadata": metadata,
        }

        # Pass through llm_result_fields (from registry._extract_entries_preview).
        llm_fields_obj = normalized_preview.get("llm_result_fields")
        if isinstance(llm_fields_obj, list):
            entry_dict["llm_result_fields"] = llm_fields_obj
        _carry_contract_fields(
            entry_dict,
            normalized_preview,
            context=f"plugins[{plugin_id}].entries_preview[{index}]",
        )

        entries.append(entry_dict)


_BENIGN_EMPTY_OBJECT_ROOT_KEYS = frozenset({
    "type",
    "properties",
    "required",
    "additionalProperties",
    "title",
    "description",
    "$schema",
    "$id",
    "$comment",
    "$defs",
    "definitions",
    "default",
    "examples",
    "minProperties",
    "maxProperties",
    "propertyNames",
    "patternProperties",
    "unevaluatedProperties",
})


def _entry_has_required_params(input_schema: object) -> bool:
    """Return True when invoking an entry with empty args cannot be proven safe.

    Uses a root-key allowlist so placeholder schemas (``additionalProperties: true``
    without ``properties``), value-restricting root constraints (``enum``, ``const``,
    non-object ``type``), and combinator/reference constraints (``allOf``, ``anyOf``,
    ``oneOf``, ``not``, ``$ref``, ``minProperties > 0``, etc.) all fail closed as
    requiring parameters while ordinary empty/optional ``properties`` schemas stay
    eligible for one-click toolbar execution.
    """
    if not isinstance(input_schema, Mapping) or not input_schema:
        return False
    if "type" in input_schema:
        schema_type = input_schema.get("type")
        if isinstance(schema_type, str):
            if schema_type != "object":
                return True
        elif isinstance(schema_type, list):
            if "object" not in schema_type:
                return True
        else:
            return True
    if "const" in input_schema:
        const_val = input_schema.get("const")
        if not isinstance(const_val, Mapping) or len(const_val) != 0:
            return True
    if "enum" in input_schema:
        enum_values = input_schema.get("enum")
        if not isinstance(enum_values, list) or not any(
            isinstance(item, Mapping) and len(item) == 0 for item in enum_values
        ):
            return True
    required = input_schema.get("required")
    if required is not None:
        if not isinstance(required, list) or any(isinstance(item, str) for item in required):
            return True
    min_props = input_schema.get("minProperties")
    if min_props is not None:
        if isinstance(min_props, bool) or not isinstance(min_props, (int, float)) or not (min_props <= 0):
            return True
    max_props = input_schema.get("maxProperties")
    if max_props is not None:
        if isinstance(max_props, bool) or not isinstance(max_props, (int, float)) or not (max_props >= 0):
            return True
    for key in input_schema:
        if key not in _BENIGN_EMPTY_OBJECT_ROOT_KEYS and key not in {"const", "enum"}:
            return True
    properties = input_schema.get("properties")
    if not isinstance(properties, Mapping) and input_schema.get("additionalProperties") is True:
        return True
    return False


def _attach_quick_action_summary_fields(entry_dict: dict[str, object], source: object) -> None:
    """Copy opt-in ``@quick_action`` flags into summary projections without altering non-quick entries."""
    is_quick = (
        bool(source.get("quick_action"))
        if isinstance(source, Mapping)
        else bool(getattr(source, "quick_action", False))
    )
    if not is_quick:
        return
    entry_dict["quick_action"] = True
    raw_cfg = (
        source.get("quick_action_config")
        if isinstance(source, Mapping)
        else getattr(source, "quick_action_config", None)
    )
    if raw_cfg is None:
        return
    if isinstance(raw_cfg, Mapping):
        icon_raw = raw_cfg.get("icon")
        priority_raw = raw_cfg.get("priority", 0)
    else:
        icon_raw = getattr(raw_cfg, "icon", None)
        priority_raw = getattr(raw_cfg, "priority", 0)
    icon = icon_raw.strip() if isinstance(icon_raw, str) and icon_raw.strip() else None
    try:
        priority = int(priority_raw) if not isinstance(priority_raw, bool) else 0
    except (TypeError, ValueError, OverflowError):
        priority = 0
    cfg: dict[str, object] = {"priority": priority}
    if icon is not None:
        cfg["icon"] = icon
    entry_dict["quick_action_config"] = cfg


def _build_entry_summaries_from_handlers(
    *,
    plugin_id: str,
    handlers_snapshot: Mapping[object, object],
) -> tuple[list[dict[str, object]], set[str]]:
    """Build the small entry projection used by the plugin list view.

    The full listing intentionally keeps input schemas and handler metadata for
    the detail and agent paths.  A list card only needs identity and display
    fields, so do not normalize or copy those potentially large objects here.
    The event-key traversal and de-duplication rules mirror
    ``_build_entries_from_handlers`` so a summary never changes entry order.
    """
    entries: list[dict[str, object]] = []
    seen: set[str] = set()
    prefix_dot = f"{plugin_id}."
    prefix_colon = f"{plugin_id}:plugin_entry:"
    for event_key_obj, handler_obj in handlers_snapshot.items():
        if not isinstance(event_key_obj, str):
            continue
        if not (event_key_obj.startswith(prefix_dot) or event_key_obj.startswith(prefix_colon)):
            continue
        meta = getattr(handler_obj, "meta", None)
        if getattr(meta, "event_type", None) != "plugin_entry":
            continue
        raw_entry_id = getattr(meta, "id", None)
        entry_id = raw_entry_id if isinstance(raw_entry_id, str) and raw_entry_id else event_key_obj
        if entry_id in seen:
            continue
        seen.add(entry_id)
        name_obj = getattr(meta, "name", "")
        description_obj = getattr(meta, "description", "")
        raw_input_schema = getattr(meta, "input_schema", None)
        summary_item: dict[str, object] = {
            "id": entry_id,
            "name": name_obj if isinstance(name_obj, (str, Mapping)) else "",
            "description": description_obj if isinstance(description_obj, (str, Mapping)) else "",
            "event_key": event_key_obj,
            "timeout": getattr(meta, "timeout", None),
            "has_input_schema": isinstance(raw_input_schema, Mapping) and bool(raw_input_schema),
            "has_required_params": _entry_has_required_params(raw_input_schema),
        }
        _attach_quick_action_summary_fields(summary_item, meta)
        entries.append(summary_item)
    return entries, seen


def _append_entry_summaries_from_preview(
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    entries: list[dict[str, object]],
    seen: set[str],
) -> None:
    preview_obj = plugin_meta.get("entries_preview")
    if not isinstance(preview_obj, list):
        return
    for preview_item in preview_obj:
        if not isinstance(preview_item, Mapping):
            continue
        entry_id_obj = preview_item.get("id")
        if not isinstance(entry_id_obj, str) or not entry_id_obj or entry_id_obj in seen:
            continue
        seen.add(entry_id_obj)
        name_obj = preview_item.get("name", "")
        description_obj = preview_item.get("description", "")
        event_key_obj = preview_item.get("event_key")
        input_schema_obj = preview_item.get("input_schema")
        summary_item: dict[str, object] = {
            "id": entry_id_obj,
            "name": name_obj if isinstance(name_obj, (str, Mapping)) else "",
            "description": description_obj if isinstance(description_obj, (str, Mapping)) else "",
            "event_key": event_key_obj
            if isinstance(event_key_obj, str) and event_key_obj
            else f"{plugin_id}.{entry_id_obj}",
            "timeout": preview_item.get("timeout"),
            "has_input_schema": isinstance(input_schema_obj, Mapping) and bool(input_schema_obj),
            "has_required_params": _entry_has_required_params(input_schema_obj),
        }
        _attach_quick_action_summary_fields(summary_item, preview_item)
        entries.append(summary_item)


def _prepare_plugin_projection(
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    running_plugin_ids: set[str],
    locale: str,
    autostart_pending_ids: frozenset[str],
    install_source_by_plugin_id: Mapping[str, LockEntry],
    install_source_by_directory_name: Mapping[str, LockEntry],
    fields: tuple[str, ...] | None = None,
    include_empty_i18n: bool = False,
    development_ids: Mapping[str, bool] | None = _NO_PROJECTS,
    autostart_store_readable: bool = True,
    denied_ids: frozenset[str] | None = None,
    policy_snapshot: Any | None = None,
) -> tuple[dict[str, object], object]:
    """Build shared card data before full or summary entry serialization."""
    from plugin.server.application.runtime.lazy_activation_service import (
        get_lazy_activation_service,
        resolve_activation_config,
    )

    plugin_info = (
        dict(plugin_meta)
        if fields is None
        else {field: plugin_meta[field] for field in fields if field in plugin_meta}
    )
    plugin_info["id"] = plugin_id
    plugin_info["autostart_pending"] = plugin_id in autostart_pending_ids
    # A workbench project in development: the task brain does not select it
    # (``nekopower.host.capabilities``); familiars still call it.
    plugin_info["in_development"] = meta_in_development(dict(plugin_meta), development_ids)
    plugin_info["consent"] = consent_summary(plugin_id, dict(plugin_meta))
    status = _resolve_plugin_status(
        plugin_id=plugin_id,
        plugin_meta=plugin_meta,
        running_plugin_ids=running_plugin_ids,
        autostart_pending_ids=autostart_pending_ids,
        autostart_store_readable=autostart_store_readable,
        denied_ids=denied_ids,
        policy_snapshot=policy_snapshot,
    )
    plugin_info["status"] = status
    activation_mode, idle_freeze_seconds = resolve_activation_config(
        plugin_id,
        plugin_meta,
        policy_snapshot=policy_snapshot,
    )
    plugin_info["runtime_activation"] = activation_mode
    plugin_info["runtime_idle_freeze_seconds"] = idle_freeze_seconds
    plugin_info["lazy_activatable"] = status == "standby"
    next_wake_at = get_lazy_activation_service().get_next_wake_at(plugin_id)
    if next_wake_at is not None:
        plugin_info["next_wake_at"] = next_wake_at
    plugin_i18n = load_plugin_i18n_from_meta(plugin_meta)
    _resolve_plugin_display_fields(plugin_info, plugin_i18n, locale=locale)
    plugin_i18n_payload = _plugin_card_i18n_payload(plugin_meta, plugin_i18n)
    if include_empty_i18n or plugin_i18n_payload:
        plugin_info["i18n"] = plugin_i18n_payload
    list_actions = resolve_i18n_refs(
        _build_plugin_list_actions_from_meta(plugin_id, plugin_meta),
        plugin_i18n,
        locale=locale,
    )
    plugin_info["list_actions"] = list_actions
    plugin_info["has_panel"] = any(
        isinstance(action, Mapping) and action.get("id") in {"open_panel", "open_ui"}
        for action in list_actions
    )
    _attach_install_source(
        plugin_info,
        plugin_id=plugin_id,
        by_plugin_id=install_source_by_plugin_id,
        by_directory_name=install_source_by_directory_name,
    )
    return plugin_info, plugin_i18n


def _development_ids(plugins_snapshot: Mapping[object, object]) -> Mapping[str, bool] | None:
    """Workbench projects in development; the store is read only when a project is listed."""
    if not any(
        isinstance(meta, Mapping) and project_source_dir(dict(meta)) is not None
        for meta in plugins_snapshot.values()
    ):
        return _NO_PROJECTS
    return development_project_ids()


_PLUGIN_SUMMARY_FIELDS = (
    "id", "name", "description", "short_description", "version", "type",
    "sdk_version", "sdk_recommended", "sdk_supported", "sdk_untested",
    "sdk_conflicts", "runtime_enabled", "runtime_auto_start",
    "runtime_activation", "runtime_idle_freeze_seconds",
    "runtime_source_missing", "runtime_load_state", "effective_source",
    "source", "author", "dependencies", "toolbar",
)


_ORIG_GET_AUTOSTART_PENDING_SNAPSHOT = get_autostart_pending_snapshot


def _read_autostart_pending_for_query() -> tuple[frozenset[str], bool]:
    if get_autostart_pending_snapshot is _ORIG_GET_AUTOSTART_PENDING_SNAPSHOT:
        from plugin.server.infrastructure.autostart_approvals import (
            get_autostart_pending_snapshot_status,
        )

        return get_autostart_pending_snapshot_status()
    return get_autostart_pending_snapshot(), True


def _read_policy_snapshot_for_query() -> Any | None:
    try:
        from plugin.server.infrastructure.tenant_policy import get_tenant_policy_store

        return get_tenant_policy_store().policy_snapshot()
    except Exception:
        return None


def _read_denied_ids_for_query(plugins_snapshot: Mapping[object, object]) -> frozenset[str]:
    try:
        from plugin.server.application.plugins.consent_service import denied_plugin_ids

        return frozenset(
            denied_plugin_ids(pid for pid in plugins_snapshot if isinstance(pid, str))
        )
    except Exception:
        return frozenset()


def _build_plugin_summary_sync(locale: str | None = None) -> list[dict[str, object]]:
    """Build the bounded card projection for ``GET /plugins?summary=true``.

    This deliberately does not call ``_build_plugin_list_sync``: doing so would
    pay the full schema/metadata serialization cost before dropping the fields.
    It reads the same immutable snapshots and keeps the same plugin and handler
    ordering, status resolution, i18n and install-source behavior.
    """
    effective_locale = locale or _resolve_default_locale()
    snapshots = _read_registry_snapshots("plugin summary")
    if snapshots is None:
        return []
    plugins_snapshot, running_plugin_ids, handlers_snapshot = snapshots
    autostart_pending_ids, autostart_store_readable = _read_autostart_pending_for_query()
    install_source_by_plugin_id, install_source_by_directory_name = _install_source_index()
    handlers_by_plugin = _index_plugin_entry_handlers(handlers_snapshot)
    development_ids = _development_ids(plugins_snapshot)
    policy_snapshot = _read_policy_snapshot_for_query()
    denied_ids = _read_denied_ids_for_query(plugins_snapshot)
    result: list[dict[str, object]] = []
    for plugin_id_obj, plugin_meta_obj in plugins_snapshot.items():
        if not isinstance(plugin_id_obj, str):
            continue
        plugin_id = plugin_id_obj
        try:
            if not isinstance(plugin_meta_obj, Mapping):
                raise TypeError("plugin metadata is not a mapping")
            plugin_meta = _normalize_mapping(plugin_meta_obj, context=f"plugins[{plugin_id}]")
            plugin_info, plugin_i18n = _prepare_plugin_projection(
                plugin_id=plugin_id,
                plugin_meta=plugin_meta,
                running_plugin_ids=running_plugin_ids,
                locale=effective_locale,
                autostart_pending_ids=autostart_pending_ids,
                autostart_store_readable=autostart_store_readable,
                install_source_by_plugin_id=install_source_by_plugin_id,
                install_source_by_directory_name=install_source_by_directory_name,
                development_ids=development_ids,
                fields=_PLUGIN_SUMMARY_FIELDS,
                include_empty_i18n=True,
                denied_ids=denied_ids,
                policy_snapshot=policy_snapshot,
            )
            plugin_handlers = handlers_snapshot if "." in plugin_id else handlers_by_plugin.get(plugin_id, {})
            entries, seen = _build_entry_summaries_from_handlers(
                plugin_id=plugin_id,
                handlers_snapshot=plugin_handlers,
            )
            _append_entry_summaries_from_preview(
                plugin_id=plugin_id,
                plugin_meta=plugin_meta,
                entries=entries,
                seen=seen,
            )
            plugin_info["entries"] = [
                resolve_i18n_refs(entry, plugin_i18n, locale=effective_locale)
                for entry in entries
            ]
            plugin_info["entry_count"] = len(entries)
            plugin_info["has_input_schema"] = any(
                entry.get("has_input_schema") is True for entry in plugin_info["entries"]
                if isinstance(entry, Mapping)
            )
            dependencies_obj = plugin_info.get("dependencies")
            plugin_info["dependency_count"] = (
                len(dependencies_obj) if isinstance(dependencies_obj, list) else 0
            )
            result.append(plugin_info)
        except (ServerDomainError, *IO_RUNTIME_ERRORS) as exc:
            _append_plugin_fallback(
                result=result,
                plugin_id=plugin_id,
                plugin_meta_obj=plugin_meta_obj,
                exc=exc,
                development_ids=development_ids,
            )
    return result


def _host_is_alive(host_obj: object) -> bool:
    try:
        return bool(hasattr(host_obj, "is_alive") and host_obj.is_alive())
    except Exception:
        return False


def _read_registry_snapshots(
    context: str,
) -> tuple[Mapping[object, object], set[str], Mapping[object, object]] | None:
    """Return ``(plugins, running plugin ids, handlers)``, or ``None`` when the
    registry is genuinely empty."""
    try:
        plugins_snapshot = state.get_plugins_snapshot_cached(timeout=2.0)
        if not plugins_snapshot:
            # The cached API intentionally collapses a lock timeout into an
            # empty mapping. Confirm emptiness under the public read lock so
            # callers can distinguish a genuinely empty registry from lock
            # contention instead of auto-disabling user plugins.
            try:
                with state.acquire_plugins_read_lock(timeout=2.0):
                    plugins_snapshot = dict(state.plugins)
            except TimeoutError as exc:
                raise _PluginRegistryUnavailableError from exc
            if not plugins_snapshot:
                return None
        hosts_snapshot = state.get_plugin_hosts_snapshot_cached(timeout=2.0)
        handlers_snapshot = state.get_event_handlers_snapshot_cached(timeout=2.0)
    except _PluginRegistryUnavailableError:
        raise
    except IO_RUNTIME_ERRORS as exc:
        logger.warning(
            "failed to get state snapshots for {}: err_type={}, err={}",
            context, type(exc).__name__, str(exc),
        )
        raise _PluginRegistryUnavailableError from exc
    running_plugin_ids = {
        plugin_id
        for plugin_id, host_obj in hosts_snapshot.items()
        if isinstance(plugin_id, str) and _host_is_alive(host_obj)
    }
    return plugins_snapshot, running_plugin_ids, handlers_snapshot


def _append_plugin_fallback(
    *,
    result: list[dict[str, object]],
    plugin_id: str,
    plugin_meta_obj: object,
    exc: Exception,
    development_ids: Mapping[str, bool] | None = _NO_PROJECTS,
) -> None:
    fallback_name = plugin_id
    fallback_description = ""
    if isinstance(plugin_meta_obj, Mapping):
        name_obj = plugin_meta_obj.get("name")
        description_obj = plugin_meta_obj.get("description")
        if isinstance(name_obj, str) and name_obj:
            fallback_name = name_obj
        if isinstance(description_obj, str):
            fallback_description = description_obj

    logger.warning(
        "error processing plugin metadata: plugin_id={}, err_type={}, err={}",
        plugin_id,
        type(exc).__name__,
        str(exc),
    )
    card: dict[str, object] = {
        "id": plugin_id,
        "name": fallback_name,
        "description": fallback_description,
        "entries": [],
        # Same rule as a full card, so a project in development stays marked.
        "in_development": isinstance(plugin_meta_obj, Mapping)
        and meta_in_development(dict(plugin_meta_obj), development_ids),
    }
    if isinstance(plugin_meta_obj, Mapping) and isinstance(plugin_meta_obj.get("source"), str):
        card["source"] = plugin_meta_obj["source"]
    result.append(card)


def _build_plugin_list_sync(
    locale: str | None = None,
    plugin_id_filter: str | None = None,
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    effective_locale = locale or _resolve_default_locale()
    snapshots = _read_registry_snapshots("plugin list")
    if snapshots is None:
        return result
    plugins_snapshot, running_plugin_ids, handlers_snapshot = snapshots

    autostart_pending_ids, autostart_store_readable = _read_autostart_pending_for_query()
    install_source_by_plugin_id, install_source_by_directory_name = _install_source_index()
    handlers_by_plugin = _index_plugin_entry_handlers(handlers_snapshot)
    development_ids = _development_ids(plugins_snapshot)
    policy_snapshot = _read_policy_snapshot_for_query()
    denied_ids = _read_denied_ids_for_query(plugins_snapshot)

    for plugin_id_obj, plugin_meta_obj in plugins_snapshot.items():
        if not isinstance(plugin_id_obj, str):
            continue
        plugin_id = plugin_id_obj
        if plugin_id_filter is not None and plugin_id != plugin_id_filter:
            continue
        try:
            if not isinstance(plugin_meta_obj, Mapping):
                raise TypeError("plugin metadata is not a mapping")

            plugin_meta = _normalize_mapping(plugin_meta_obj, context=f"plugins[{plugin_id}]")
            plugin_info, plugin_i18n = _prepare_plugin_projection(
                plugin_id=plugin_id,
                plugin_meta=plugin_meta,
                running_plugin_ids=running_plugin_ids,
                locale=effective_locale,
                autostart_pending_ids=autostart_pending_ids,
                autostart_store_readable=autostart_store_readable,
                install_source_by_plugin_id=install_source_by_plugin_id,
                install_source_by_directory_name=install_source_by_directory_name,
                development_ids=development_ids,
                denied_ids=denied_ids,
                policy_snapshot=policy_snapshot,
            )
            plugin_info.pop("entries_preview", None)

            # The normal event-key spelling is unambiguous and uses the
            # indexed bucket.  Keep the full snapshot for plugin ids that can
            # contain dots so the legacy prefix matching remains lossless.
            plugin_handlers = handlers_by_plugin.get(plugin_id)
            if "." in plugin_id:
                # ``foo.bar.entry`` does not tell us whether ``foo`` or
                # ``foo.bar`` owns the entry.  Preserve the old prefix scan
                # for dotted ids; ordinary ids still use the O(H) index.
                plugin_handlers = handlers_snapshot
            entries, seen = _build_entries_from_handlers(
                plugin_id=plugin_id,
                handlers_snapshot=plugin_handlers or {},
                plugin_meta=plugin_meta,
                locale=effective_locale,
            )
            _append_entries_from_preview(
                plugin_id=plugin_id,
                plugin_meta=plugin_meta,
                entries=entries,
                seen=seen,
            )
            entries = [
                resolve_i18n_refs(entry, plugin_i18n, locale=effective_locale)  # type: ignore[misc]
                for entry in entries
                if isinstance(entry, dict)
            ]

            plugin_info["entries"] = entries
            result.append(plugin_info)
        except ServerDomainError as exc:
            _append_plugin_fallback(
                result=result,
                plugin_id=plugin_id,
                plugin_meta_obj=plugin_meta_obj,
                exc=exc,
                development_ids=development_ids,
            )
        except IO_RUNTIME_ERRORS as exc:
            _append_plugin_fallback(
                result=result,
                plugin_id=plugin_id,
                plugin_meta_obj=plugin_meta_obj,
                exc=exc,
                development_ids=development_ids,
            )

    return result


def _overlay_standby_status_sync(
    normalized: dict[str, object],
    plugin_id: str | None,
) -> dict[str, object]:
    """Promote synthetic ``stopped`` status entries to ``standby`` when lazy standby is active."""

    def _is_synthetic_stopped(entry: object) -> bool:
        if not isinstance(entry, Mapping):
            return False
        if entry.get("source") != "main_process_synthetic":
            return False
        inner = entry.get("status")
        if isinstance(inner, Mapping):
            return inner.get("status") == "stopped"
        return inner == "stopped"

    if plugin_id is not None:
        if not _is_synthetic_stopped(normalized):
            return normalized
        candidate_ids = [plugin_id]
    else:
        candidate_ids = [
            pid for pid, entry in normalized.items()
            if isinstance(pid, str) and _is_synthetic_stopped(entry)
        ]
        if not candidate_ids:
            return normalized

    snapshots = _read_registry_snapshots("plugin status")
    if snapshots is None:
        return normalized
    plugins_snapshot, running_plugin_ids, _ = snapshots
    relevant_meta = {
        pid: plugins_snapshot[pid]
        for pid in candidate_ids
        if pid in plugins_snapshot and isinstance(plugins_snapshot[pid], Mapping)
    }
    if not relevant_meta:
        return normalized

    autostart_pending_ids, autostart_store_readable = _read_autostart_pending_for_query()
    policy_snapshot = _read_policy_snapshot_for_query()
    denied_ids = _read_denied_ids_for_query(relevant_meta)

    from plugin.server.application.runtime.lazy_activation_service import (
        get_lazy_activation_service,
    )

    lazy_service = get_lazy_activation_service()

    def _mark_standby(entry: Mapping[str, object]) -> dict[str, object]:
        updated = dict(entry)
        inner = updated.get("status")
        if isinstance(inner, Mapping):
            updated["status"] = {**inner, "status": "standby"}
        else:
            updated["status"] = "standby"
        return updated

    if plugin_id is not None:
        pmeta = relevant_meta.get(plugin_id)
        if pmeta is not None and lazy_service.is_standby_for_meta(
            plugin_id,
            pmeta,
            running_plugin_ids=running_plugin_ids,
            autostart_pending_ids=autostart_pending_ids,
            autostart_store_readable=autostart_store_readable,
            denied_ids=denied_ids,
            policy_snapshot=policy_snapshot,
        ):
            return _mark_standby(normalized)
        return normalized

    updated_map = dict(normalized)
    for pid, pmeta in relevant_meta.items():
        if lazy_service.is_standby_for_meta(
            pid,
            pmeta,
            running_plugin_ids=running_plugin_ids,
            autostart_pending_ids=autostart_pending_ids,
            autostart_store_readable=autostart_store_readable,
            denied_ids=denied_ids,
            policy_snapshot=policy_snapshot,
        ):
            entry = updated_map.get(pid)
            if isinstance(entry, Mapping):
                updated_map[pid] = _mark_standby(entry)
    return updated_map


class PluginQueryService:
    async def get_plugin_status(self, plugin_id: str | None) -> dict[str, object]:
        try:
            if plugin_id is None:
                raw_status = await asyncio.to_thread(status_manager.get_plugin_status)
                if not isinstance(raw_status, Mapping):
                    raise ServerDomainError(
                        code="INVALID_DATA_SHAPE",
                        message="status manager returned non-object",
                        status_code=500,
                        details={"result_type": type(raw_status).__name__},
                    )
                normalized_map = _normalize_mapping(raw_status, context="plugin_status")
                overlaid = await asyncio.to_thread(_overlay_standby_status_sync, normalized_map, None)
                return {
                    "plugins": overlaid,
                    "time": now_iso(),
                }

            raw_status = await asyncio.to_thread(status_manager.get_plugin_status, plugin_id)
            if not isinstance(raw_status, Mapping):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message="status manager returned non-object",
                    status_code=500,
                    details={"plugin_id": plugin_id, "result_type": type(raw_status).__name__},
                )
            normalized = _normalize_mapping(raw_status, context=f"plugin_status[{plugin_id}]")
            normalized = await asyncio.to_thread(_overlay_standby_status_sync, normalized, plugin_id)
            if "time" not in normalized:
                normalized["time"] = now_iso()
            return normalized
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin_status failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_STATUS_QUERY_FAILED",
                message="Failed to query plugin status",
                status_code=500,
                details={
                    "plugin_id": plugin_id or "",
                    "error_type": type(exc).__name__,
                },
            ) from exc

    async def list_plugins(
        self,
        locale: str | None = None,
        *,
        summary: bool = False,
    ) -> dict[str, object]:
        try:
            builder = _build_plugin_summary_sync if summary else _build_plugin_list_sync
            raw_plugins = await asyncio.to_thread(builder, locale)
            if not isinstance(raw_plugins, list):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message="plugin list result is not an array",
                    status_code=500,
                    details={"result_type": type(raw_plugins).__name__},
                )

            normalized_plugins = _normalize_plugin_entries(raw_plugins)
            return {
                "plugins": normalized_plugins,
                "message": "" if normalized_plugins else "no plugins registered",
            }
        except _PluginRegistryUnavailableError as exc:
            raise ServerDomainError(
                code="PLUGIN_REGISTRY_UNAVAILABLE",
                message="Plugin registry is temporarily unavailable",
                status_code=503,
            ) from exc
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "list_plugins failed: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_LIST_FAILED",
                message="Failed to list plugins",
                status_code=500,
                details={"error_type": type(exc).__name__},
            ) from exc

    async def get_plugin(self, plugin_id: str, locale: str | None = None) -> dict[str, object]:
        """Return one full plugin card without constructing every other card."""
        try:
            raw_plugins = await asyncio.to_thread(
                _build_plugin_list_sync,
                locale,
                plugin_id,
            )
            normalized_plugins = _normalize_plugin_entries(raw_plugins)
            if not normalized_plugins:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' was not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )
            return {"plugin": normalized_plugins[0]}
        except _PluginRegistryUnavailableError as exc:
            raise ServerDomainError(
                code="PLUGIN_REGISTRY_UNAVAILABLE",
                message="Plugin registry is temporarily unavailable",
                status_code=503,
            ) from exc
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_QUERY_FAILED",
                message="Failed to query plugin",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc
