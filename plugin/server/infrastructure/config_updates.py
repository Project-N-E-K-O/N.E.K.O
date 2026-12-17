from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from fastapi import HTTPException

from plugin.logging_config import get_logger
from plugin.server.application.config.validation import validate_config_updates
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_locking import file_lock, get_plugin_update_lock, plugin_config_file_lock
from plugin.server.infrastructure.config_merge import deep_merge
from plugin.server.infrastructure.config_paths import (
    ensure_plugin_runtime_config,
    get_plugin_manifest_path,
)
from plugin.server.infrastructure.config_protected import (
    MANIFEST_ONLY_TOP_LEVEL_SECTIONS,
    strip_manifest_only_sections,
    validate_protected_fields_unchanged,
)
from plugin.server.infrastructure.config_queries import load_plugin_config
from plugin.server.infrastructure.config_storage import ConfigCommitGuard, atomic_write_bytes, atomic_write_text
from plugin.server.infrastructure.config_toml import (
    dump_toml_bytes,
    load_toml_from_file,
    load_toml_from_stream,
    parse_toml_text,
)

logger = get_logger("server.infrastructure.config_updates")

_CONFIG_UPDATE_RUNTIME_ERRORS = (OSError, RuntimeError, ValueError, TypeError)


def _ensure_string_key_mapping(value: object, *, field: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise HTTPException(status_code=400, detail=f"{field} must be an object")
    normalized: dict[str, object] = {}
    for key_obj, item in value.items():
        if not isinstance(key_obj, str):
            raise HTTPException(status_code=400, detail=f"{field} keys must be strings")
        normalized[key_obj] = item
    return normalized


def _validate_toml_config_updates(
    *,
    manifest_config: Mapping[str, object],
    parsed_new: Mapping[str, object],
) -> None:
    """Validate raw TOML payload with both manifest protected-field checks and schema rules."""
    validate_protected_fields_unchanged(
        manifest_config=manifest_config,
        new_config=parsed_new,
    )
    # Build a validation copy where unchanged manifest plugin.id / plugin.entry
    # (already verified equal to manifest above) are removed before running
    # validate_config_updates, which forbids modifying protected paths while
    # still validating plugin.name/version/author/sdk/dependency and root types.
    validation_payload: dict[str, object] = dict(parsed_new)
    manifest_plugin = manifest_config.get("plugin")
    incoming_plugin = parsed_new.get("plugin")
    if isinstance(manifest_plugin, Mapping) and isinstance(incoming_plugin, Mapping):
        filtered_plugin = dict(incoming_plugin)
        for protected_key in ("id", "entry"):
            if (
                protected_key in filtered_plugin
                and manifest_plugin.get(protected_key) is not None
                and filtered_plugin.get(protected_key) == manifest_plugin.get(protected_key)
            ):
                filtered_plugin.pop(protected_key, None)
        validation_payload["plugin"] = filtered_plugin
    try:
        validate_config_updates(updates=validation_payload)
    except ServerDomainError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _load_manifest_config_for_update(*, operation: str, plugin_id: str) -> dict[str, object]:
    try:
        manifest_path = get_plugin_manifest_path(plugin_id)
        return load_toml_from_file(manifest_path)
    except HTTPException as exc:
        _log_config_path_resolution_failure(operation=operation, plugin_id=plugin_id, exc=exc)
        raise
    except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
        _log_config_path_resolution_failure(operation=operation, plugin_id=plugin_id, exc=exc)
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to load manifest config for {plugin_id} "
                f"while {operation}: {type(exc).__name__}: {exc}"
            ),
        ) from exc


def _probe_path_value(probe: object) -> object:
    try:
        if callable(probe):
            return probe()
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return f"unknown({type(exc).__name__}: {exc})"
    return "unknown"


def _describe_config_path(config_path: Path) -> str:
    parent = config_path.parent
    return (
        f"exists={_probe_path_value(config_path.exists)}, "
        f"is_file={_probe_path_value(config_path.is_file)}, "
        f"file_writable={_probe_path_value(lambda: os.access(config_path, os.W_OK))}, "
        f"parent={parent}, "
        f"parent_exists={_probe_path_value(parent.exists)}, "
        f"parent_writable={_probe_path_value(lambda: os.access(parent, os.W_OK))}"
    )


def _log_config_update_start(*, operation: str, plugin_id: str, config_path: Path) -> None:
    logger.info(
        "Plugin config {} started: plugin_id={}, config_path={}, path_state={}",
        operation,
        plugin_id,
        config_path,
        _describe_config_path(config_path),
    )


def _log_config_path_resolution_failure(
    *,
    operation: str,
    plugin_id: str,
    exc: BaseException,
) -> None:
    logger.exception(
        "Plugin config {} failed: plugin_id={}, stage=resolve_path, err_type={}, err={}",
        operation,
        plugin_id,
        type(exc).__name__,
        str(exc),
    )


def _log_config_update_success(*, operation: str, plugin_id: str, config_path: Path) -> None:
    logger.info(
        "Plugin config {} persisted: plugin_id={}, config_path={}, path_state={}",
        operation,
        plugin_id,
        config_path,
        _describe_config_path(config_path),
    )


def _log_config_update_failure(
    *,
    operation: str,
    plugin_id: str,
    config_path: Path,
    stage: str,
    exc: BaseException,
) -> None:
    logger.exception(
        "Plugin config {} failed: plugin_id={}, config_path={}, stage={}, err_type={}, err={}, path_state={}",
        operation,
        plugin_id,
        config_path,
        stage,
        type(exc).__name__,
        str(exc),
        _describe_config_path(config_path),
    )


def _resolve_config_path_for_update(*, operation: str, plugin_id: str) -> Path:
    try:
        return ensure_plugin_runtime_config(plugin_id)
    except HTTPException as exc:
        _log_config_path_resolution_failure(operation=operation, plugin_id=plugin_id, exc=exc)
        raise
    except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
        _log_config_path_resolution_failure(operation=operation, plugin_id=plugin_id, exc=exc)
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to resolve plugin config path for {plugin_id} "
                f"while {operation}: {type(exc).__name__}: {exc}"
            ),
        ) from exc


def replace_plugin_config(
    plugin_id: str,
    new_config: dict[str, object],
    *,
    commit_guard: ConfigCommitGuard | None = None,
) -> dict[str, object]:
    normalized_new_config = _ensure_string_key_mapping(new_config, field="config")
    operation = "replace"
    manifest_config = _load_manifest_config_for_update(operation=operation, plugin_id=plugin_id)
    config_path = _resolve_config_path_for_update(operation=operation, plugin_id=plugin_id)
    lock = get_plugin_update_lock(plugin_id)
    with lock:
        stage = "open"
        _log_config_update_start(operation=operation, plugin_id=plugin_id, config_path=config_path)
        try:
            with plugin_config_file_lock(config_path):
                with config_path.open("r+b") as file_obj:
                    stage = "lock"
                    with file_lock(file_obj):
                        stage = "validate"
                        validate_protected_fields_unchanged(
                            manifest_config=manifest_config,
                            new_config=normalized_new_config,
                        )
                        stage = "purify"
                        purified_config = strip_manifest_only_sections(normalized_new_config)
                        stage = "serialize"
                        payload = dump_toml_bytes(purified_config)
                stage = "atomic_write"
                atomic_write_bytes(
                    target=config_path,
                    payload=payload,
                    prefix=".plugin_config_",
                    commit_guard=commit_guard,
                )
            _log_config_update_success(operation=operation, plugin_id=plugin_id, config_path=config_path)
        except HTTPException as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise
        except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Failed to replace plugin config at {config_path} "
                    f"while {stage}: {type(exc).__name__}: {exc}"
                ),
            ) from exc

    try:
        updated = load_plugin_config(plugin_id)
    except HTTPException as exc:
        _log_config_update_failure(
            operation="replace",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise
    except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
        _log_config_update_failure(
            operation="replace",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to reload plugin config after replace at {config_path}: "
                f"{type(exc).__name__}: {exc}"
            ),
        ) from exc
    logger.info("Replaced config for plugin {}", plugin_id)
    return {
        "success": True,
        "plugin_id": plugin_id,
        "config": updated["config"],
        "requires_reload": True,
        "message": "Config updated successfully",
    }


def update_plugin_config(
    plugin_id: str,
    updates: dict[str, object],
    *,
    commit_guard: ConfigCommitGuard | None = None,
) -> dict[str, object]:
    normalized_updates = _ensure_string_key_mapping(updates, field="updates")
    operation = "update"
    manifest_config = _load_manifest_config_for_update(operation=operation, plugin_id=plugin_id)
    config_path = _resolve_config_path_for_update(operation=operation, plugin_id=plugin_id)
    lock = get_plugin_update_lock(plugin_id)
    with lock:
        stage = "open"
        _log_config_update_start(operation=operation, plugin_id=plugin_id, config_path=config_path)
        try:
            with plugin_config_file_lock(config_path):
                with config_path.open("r+b") as file_obj:
                    stage = "lock"
                    with file_lock(file_obj):
                        stage = "read"
                        current_config = load_toml_from_stream(file_obj, context=f"{plugin_id}.plugin.toml")
                        stage = "validate"
                        validate_protected_fields_unchanged(
                            manifest_config=manifest_config,
                            new_config=normalized_updates,
                        )
                        stage = "merge"
                        purified_current = strip_manifest_only_sections(current_config)
                        purified_updates = strip_manifest_only_sections(normalized_updates)
                        merged = strip_manifest_only_sections(
                            deep_merge(purified_current, purified_updates)
                        )
                        stage = "serialize"
                        payload = dump_toml_bytes(merged)
                stage = "atomic_write"
                atomic_write_bytes(
                    target=config_path,
                    payload=payload,
                    prefix=".plugin_config_",
                    commit_guard=commit_guard,
                )
            _log_config_update_success(operation=operation, plugin_id=plugin_id, config_path=config_path)
        except HTTPException as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise
        except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Failed to update plugin config at {config_path} "
                    f"while {stage}: {type(exc).__name__}: {exc}"
                ),
            ) from exc

    try:
        updated = load_plugin_config(plugin_id)
    except HTTPException as exc:
        _log_config_update_failure(
            operation="update",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise
    except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
        _log_config_update_failure(
            operation="update",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to reload plugin config after update at {config_path}: "
                f"{type(exc).__name__}: {exc}"
            ),
        ) from exc
    logger.info("Updated config for plugin {}", plugin_id)
    return {
        "success": True,
        "plugin_id": plugin_id,
        "config": updated["config"],
        "requires_reload": True,
        "message": "Config updated successfully",
    }


def update_plugin_config_toml(plugin_id: str, toml_text: str) -> dict[str, object]:
    if toml_text is None:
        raise HTTPException(status_code=400, detail="toml_text cannot be None")

    parsed_new = parse_toml_text(toml_text, context=f"{plugin_id}.plugin.toml")
    operation = "toml_update"
    manifest_config = _load_manifest_config_for_update(operation=operation, plugin_id=plugin_id)
    config_path = _resolve_config_path_for_update(operation=operation, plugin_id=plugin_id)
    lock = get_plugin_update_lock(plugin_id)
    with lock:
        stage = "open"
        _log_config_update_start(operation=operation, plugin_id=plugin_id, config_path=config_path)
        try:
            with plugin_config_file_lock(config_path):
                with config_path.open("r+b") as file_obj:
                    stage = "lock"
                    with file_lock(file_obj):
                        stage = "validate"
                        _validate_toml_config_updates(
                            manifest_config=manifest_config,
                            parsed_new=parsed_new,
                        )
                        stage = "purify"
                        has_manifest_only = any(
                            section in parsed_new for section in MANIFEST_ONLY_TOP_LEVEL_SECTIONS
                        )
                        purified_payload = (
                            dump_toml_bytes(strip_manifest_only_sections(parsed_new))
                            if has_manifest_only
                            else None
                        )
                stage = "atomic_write"
                if purified_payload is not None:
                    atomic_write_bytes(
                        target=config_path,
                        payload=purified_payload,
                        prefix=".plugin_config_",
                    )
                else:
                    atomic_write_text(
                        target=config_path,
                        text=toml_text,
                        prefix=".plugin_config_",
                    )
            _log_config_update_success(operation=operation, plugin_id=plugin_id, config_path=config_path)
        except HTTPException as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise
        except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
            _log_config_update_failure(
                operation=operation,
                plugin_id=plugin_id,
                config_path=config_path,
                stage=stage,
                exc=exc,
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Failed to update plugin TOML config at {config_path} "
                    f"while {stage}: {type(exc).__name__}: {exc}"
                ),
            ) from exc

    try:
        updated = load_plugin_config(plugin_id)
    except HTTPException as exc:
        _log_config_update_failure(
            operation="toml_update",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise
    except _CONFIG_UPDATE_RUNTIME_ERRORS as exc:
        _log_config_update_failure(
            operation="toml_update",
            plugin_id=plugin_id,
            config_path=config_path,
            stage="reload",
            exc=exc,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                f"Failed to reload plugin config after TOML update at {config_path}: "
                f"{type(exc).__name__}: {exc}"
            ),
        ) from exc
    logger.info("Updated TOML config for plugin {}", plugin_id)
    return {
        "success": True,
        "plugin_id": plugin_id,
        "config": updated["config"],
        "requires_reload": True,
        "message": "Config updated successfully",
    }
