"""User-level persistence for per-plugin runtime toggles.

Backed by :class:`HostStateStore` (``plugin_host_state.json``) under
``plugins.<plugin_id>.runtime.{enabled, auto_start}``.

Only entries the user actually toggled are stored as non-null fields; untouched
plugins inherit their manifest defaults. Legacy boolean representations remain
accepted by the public API and represent an ``enabled`` override only.

When ``HostStateStore`` enters ``corrupt_locked`` mode, read getters fall back
to ``None`` (manifest defaults) while writes fail closed with
:class:`RuntimeOverrideWriteError` without modifying the damaged file on disk.
"""

from __future__ import annotations

import threading
from typing import Any, Iterable, Mapping

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    get_host_state_store,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_default_runtime_entry,
)

logger = get_logger("server.infrastructure.runtime_overrides")

OVERRIDES_FILENAME = HOST_STATE_FILENAME
LEGACY_OVERRIDES_FILENAME = "plugin_runtime_overrides.json"

_cache_lock = threading.Lock()
RuntimeOverride = bool | dict[str, bool]

_cache: dict[str, RuntimeOverride] | None = None
_cache_write_blocked_by_invalid_content = False
_cache_store_key: tuple[object, int] | None = None


class RuntimeOverridePersistenceError(OSError):
    """Base error for durable runtime-preference storage failures."""


class RuntimeOverrideReadError(RuntimeOverridePersistenceError):
    """The persisted runtime preferences could not be read safely."""


class RuntimeOverrideWriteError(RuntimeOverridePersistenceError):
    """Runtime preferences could not be committed to durable storage."""


def _coerce_overrides_with_status(
    raw: object,
) -> tuple[dict[str, RuntimeOverride], bool]:
    if not isinstance(raw, Mapping):
        raise RuntimeOverrideReadError(
            f"{OVERRIDES_FILENAME} must contain a JSON object"
        )
    result: dict[str, RuntimeOverride] = {}
    invalid_content_found = False
    for key, value in raw.items():
        if not isinstance(key, str):
            invalid_content_found = True
            logger.warning(
                "Ignoring runtime override with invalid plugin id in {}",
                OVERRIDES_FILENAME,
            )
            continue
        if isinstance(value, bool):
            result[key] = value
            continue
        if isinstance(value, Mapping):
            unknown_fields = set(value) - {"enabled", "auto_start"}
            invalid_fields = {
                field
                for field in ("enabled", "auto_start")
                if field in value and not isinstance(value[field], bool)
            }
            if unknown_fields:
                invalid_content_found = True
                logger.warning(
                    "Ignoring unknown runtime override fields for plugin {} in {}: {}",
                    key,
                    OVERRIDES_FILENAME,
                    sorted(str(field) for field in unknown_fields),
                )
            if invalid_fields:
                invalid_content_found = True
                logger.warning(
                    "Ignoring runtime override entry with invalid fields for plugin {} in {}: {}",
                    key,
                    OVERRIDES_FILENAME,
                    sorted(invalid_fields),
                )
                continue
            normalized = {
                field: field_value
                for field in ("enabled", "auto_start")
                if isinstance((field_value := value.get(field)), bool)
            }
            if normalized:
                result[key] = normalized
            else:
                invalid_content_found = True
                logger.warning(
                    "Ignoring invalid runtime override entry for plugin {} in {}",
                    key,
                    OVERRIDES_FILENAME,
                )
            continue
        invalid_content_found = True
        logger.warning(
            "Ignoring invalid runtime override entry for plugin {} in {}",
            key,
            OVERRIDES_FILENAME,
        )
    return result, invalid_content_found


def _coerce_overrides(raw: object) -> dict[str, RuntimeOverride]:
    result, _invalid_content_found = _coerce_overrides_with_status(raw)
    return result


def _extract_overrides_from_snapshot(snap: Mapping[str, Any]) -> dict[str, RuntimeOverride]:
    result: dict[str, RuntimeOverride] = {}
    plugins = snap.get("plugins")
    if not isinstance(plugins, Mapping):
        return result
    for plugin_id, entry in plugins.items():
        if not isinstance(plugin_id, str) or not isinstance(entry, Mapping):
            continue
        runtime = entry.get("runtime")
        if not isinstance(runtime, Mapping):
            continue
        enabled = runtime.get("enabled")
        auto_start = runtime.get("auto_start")
        has_enabled = isinstance(enabled, bool)
        has_auto_start = isinstance(auto_start, bool)
        if has_enabled and not has_auto_start:
            result[plugin_id] = enabled
        elif has_enabled or has_auto_start:
            item: dict[str, bool] = {}
            if has_enabled:
                item["enabled"] = enabled
            if has_auto_start:
                item["auto_start"] = auto_start
            result[plugin_id] = item
    return result


def _entry_is_empty(entry: Mapping[str, Any]) -> bool:
    return (
        entry.get("install") is None
        and entry.get("runtime") == make_default_runtime_entry()
        and entry.get("permissions") == make_default_permissions_entry()
    )


def _load_from_disk() -> dict[str, RuntimeOverride]:
    store = get_host_state_store()
    try:
        store.refresh_if_changed()
        snap = store.snapshot()
    except ServerDomainError as exc:
        logger.error(
            "Failed to load plugin runtime overrides from {}: {}",
            HOST_STATE_FILENAME,
            exc.code,
        )
        raise RuntimeOverrideReadError(
            f"Failed to load plugin runtime overrides from {HOST_STATE_FILENAME}"
        ) from exc
    except Exception as exc:
        logger.error(
            "Failed to load plugin runtime overrides from {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideReadError(
            f"Failed to load plugin runtime overrides from {HOST_STATE_FILENAME}"
        ) from exc
    return _extract_overrides_from_snapshot(snap)


_DEFAULT_LOAD_FROM_DISK = _load_from_disk


def _save_to_disk(overrides: dict[str, RuntimeOverride]) -> None:
    """Compatibility helper retained for test fixtures and direct unit tests."""
    store = get_host_state_store()

    def _apply(draft: dict[str, Any]) -> None:
        plugins = draft["plugins"]
        for plugin_id in list(plugins.keys()):
            if plugin_id not in overrides:
                entry = plugins[plugin_id]
                entry["runtime"]["enabled"] = None
                entry["runtime"]["auto_start"] = None
                if _entry_is_empty(entry):
                    del plugins[plugin_id]

        for plugin_id, value in overrides.items():
            entry = plugins.setdefault(plugin_id, make_default_plugin_entry())
            if isinstance(value, bool):
                entry["runtime"]["enabled"] = value
                entry["runtime"]["auto_start"] = None
            elif isinstance(value, Mapping):
                enabled = value.get("enabled")
                auto_start = value.get("auto_start")
                entry["runtime"]["enabled"] = enabled if isinstance(enabled, bool) else None
                entry["runtime"]["auto_start"] = (
                    auto_start if isinstance(auto_start, bool) else None
                )

    try:
        store.mutate(_apply)
    except Exception as exc:
        logger.error(
            "Failed to persist plugin runtime overrides to {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideWriteError(
            f"Failed to persist plugin runtime overrides to {HOST_STATE_FILENAME}"
        ) from exc


_DEFAULT_SAVE_TO_DISK = _save_to_disk


def _is_mocked() -> bool:
    return (
        _load_from_disk is not _DEFAULT_LOAD_FROM_DISK
        or _save_to_disk is not _DEFAULT_SAVE_TO_DISK
    )


def _extract_single_override(
    snap: Mapping[str, Any], plugin_id: str
) -> RuntimeOverride | None:
    plugins = snap.get("plugins")
    if not isinstance(plugins, Mapping):
        return None
    entry = plugins.get(plugin_id)
    if not isinstance(entry, Mapping):
        return None
    runtime = entry.get("runtime")
    if not isinstance(runtime, Mapping):
        return None
    enabled = runtime.get("enabled")
    auto_start = runtime.get("auto_start")
    has_enabled = isinstance(enabled, bool)
    has_auto_start = isinstance(auto_start, bool)
    if has_enabled and not has_auto_start:
        return enabled
    if has_enabled or has_auto_start:
        item: dict[str, bool] = {}
        if has_enabled:
            item["enabled"] = enabled
        if has_auto_start:
            item["auto_start"] = auto_start
        return item
    return None


def _clear_plugin_override_in_draft(draft: dict[str, Any], plugin_id: str) -> None:
    plugins = draft["plugins"]
    entry = plugins.get(plugin_id)
    if not isinstance(entry, dict):
        return
    runtime = entry.get("runtime")
    if isinstance(runtime, dict):
        runtime["enabled"] = None
        runtime["auto_start"] = None
    if _entry_is_empty(entry):
        del plugins[plugin_id]


def _mutate_host_state(fn: Any) -> Any:
    store = get_host_state_store()
    try:
        return store.mutate(fn, skip_if_unchanged=True)
    except Exception as exc:
        logger.error(
            "Failed to persist plugin runtime overrides to {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideWriteError(
            f"Failed to persist plugin runtime overrides to {HOST_STATE_FILENAME}"
        ) from exc


def load_runtime_overrides() -> dict[str, RuntimeOverride]:
    """Return a fresh snapshot of the persisted overrides."""
    with _cache_lock:
        current = _load_from_disk()
        return {
            plugin_id: dict(override) if isinstance(override, Mapping) else override
            for plugin_id, override in current.items()
        }


def _get_runtime_override_entry(plugin_id: str) -> RuntimeOverride | None:
    if not plugin_id:
        return None
    try:
        return load_runtime_overrides().get(plugin_id)
    except RuntimeOverrideReadError as exc:
        # Runtime preferences are an optional layer over the manifest. A damaged
        # preferences file must not make every plugin undiscoverable or prevent a
        # direct/autostart attempt from falling back to manifest defaults. Writes
        # remain strict, so a later toggle cannot silently overwrite that file.
        logger.warning(
            "Ignoring unreadable plugin runtime overrides for plugin {}: {}",
            plugin_id,
            exc,
        )
        return None


def get_runtime_override_entry(plugin_id: str) -> RuntimeOverride | None:
    """Return an exact, detached snapshot of one persisted preference entry."""
    override = _get_runtime_override_entry(plugin_id)
    return dict(override) if isinstance(override, Mapping) else override


def get_runtime_override(plugin_id: str) -> bool | None:
    """Return the persisted override for ``plugin_id`` or ``None`` if unset."""
    override = _get_runtime_override_entry(plugin_id)
    if isinstance(override, bool):
        return override
    if isinstance(override, Mapping):
        enabled = override.get("enabled")
        return enabled if isinstance(enabled, bool) else None
    return None


def get_runtime_auto_start_override(plugin_id: str) -> bool | None:
    """Return the user's auto-start preference, if one was persisted."""
    override = _get_runtime_override_entry(plugin_id)
    if not isinstance(override, Mapping):
        return None
    auto_start = override.get("auto_start")
    return auto_start if isinstance(auto_start, bool) else None


def set_runtime_override(
    plugin_id: str,
    enabled: bool,
    *,
    auto_start: bool | None = None,
) -> None:
    """Persist user runtime preferences for ``plugin_id``.

    ``enabled`` is always updated. When ``auto_start`` is omitted, an existing
    auto-start preference is preserved; when provided, both fields are stored
    together.
    """
    if not plugin_id:
        return
    with _cache_lock:
        if _is_mocked():
            current = _load_from_disk()
            new_value: RuntimeOverride
            if auto_start is None:
                existing = current.get(plugin_id)
                if isinstance(existing, Mapping):
                    new_value = dict(existing)
                    new_value["enabled"] = enabled
                else:
                    new_value = enabled
            else:
                new_value = {"enabled": enabled, "auto_start": auto_start}
            if current.get(plugin_id) == new_value:
                return
            candidate = dict(current)
            candidate[plugin_id] = new_value
            _save_to_disk(candidate)
            return

        def _apply(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
            entry["runtime"]["enabled"] = enabled
            if auto_start is not None:
                entry["runtime"]["auto_start"] = auto_start

        _mutate_host_state(_apply)


def set_runtime_auto_start_override(plugin_id: str, auto_start: bool) -> None:
    """Persist only the auto-start preference for ``plugin_id``."""
    if not plugin_id:
        return
    with _cache_lock:
        if _is_mocked():
            current = _load_from_disk()
            existing = current.get(plugin_id)
            new_value: dict[str, bool]
            if isinstance(existing, Mapping):
                new_value = dict(existing)
            elif isinstance(existing, bool):
                new_value = {"enabled": existing}
            else:
                new_value = {}
            new_value["auto_start"] = auto_start
            if existing == new_value:
                return
            candidate = dict(current)
            candidate[plugin_id] = new_value
            _save_to_disk(candidate)
            return

        def _apply(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
            entry["runtime"]["auto_start"] = auto_start

        _mutate_host_state(_apply)


def migrate_runtime_override(
    stale_plugin_ids: Iterable[str],
    target_plugin_id: str,
    enabled: bool,
    *,
    auto_start: bool | None = None,
) -> None:
    """Migrate and update a preference after runtime plugin-ID resolution."""
    if not target_plugin_id:
        return
    stale_ids = tuple(
        dict.fromkeys(
            plugin_id
            for plugin_id in stale_plugin_ids
            if plugin_id and plugin_id != target_plugin_id
        )
    )
    if not stale_ids:
        set_runtime_override(target_plugin_id, enabled, auto_start=auto_start)
        return

    with _cache_lock:
        if _is_mocked():
            current = _load_from_disk()
            existing = next(
                (
                    current[plugin_id]
                    for plugin_id in reversed(stale_ids)
                    if plugin_id in current
                ),
                current.get(target_plugin_id),
            )
            if auto_start is None:
                if isinstance(existing, Mapping):
                    new_value: RuntimeOverride = dict(existing)
                    new_value["enabled"] = enabled
                else:
                    new_value = enabled
            else:
                new_value = {"enabled": enabled, "auto_start": auto_start}

            candidate = dict(current)
            for plugin_id in stale_ids:
                candidate.pop(plugin_id, None)
            candidate[target_plugin_id] = new_value
            if candidate == current:
                return
            _save_to_disk(candidate)
            return

        def _apply(draft: dict[str, Any]) -> None:
            existing = next(
                (
                    override
                    for plugin_id in reversed(stale_ids)
                    if (override := _extract_single_override(draft, plugin_id)) is not None
                ),
                _extract_single_override(draft, target_plugin_id),
            )
            for plugin_id in stale_ids:
                _clear_plugin_override_in_draft(draft, plugin_id)
            target_entry = draft["plugins"].setdefault(
                target_plugin_id, make_default_plugin_entry()
            )
            target_entry["runtime"]["enabled"] = enabled
            if auto_start is not None:
                target_entry["runtime"]["auto_start"] = auto_start
            elif isinstance(existing, Mapping) and isinstance(
                existing.get("auto_start"), bool
            ):
                target_entry["runtime"]["auto_start"] = existing["auto_start"]
            else:
                target_entry["runtime"]["auto_start"] = None

        _mutate_host_state(_apply)


def clear_runtime_override(plugin_id: str) -> None:
    """Remove the override for ``plugin_id`` (e.g. when the plugin is deleted)."""
    if not plugin_id:
        return
    with _cache_lock:
        if _is_mocked():
            current = _load_from_disk()
            if plugin_id not in current:
                return
            candidate = dict(current)
            candidate.pop(plugin_id, None)
            _save_to_disk(candidate)
            return

        def _apply(draft: dict[str, Any]) -> None:
            _clear_plugin_override_in_draft(draft, plugin_id)

        _mutate_host_state(_apply)


def restore_runtime_override(
    plugin_id: str,
    snapshot: RuntimeOverride | None,
    *,
    expected_current: RuntimeOverride | None,
) -> bool:
    """Restore an exact snapshot only if no newer preference replaced it."""
    if not plugin_id:
        return False

    restored: RuntimeOverride | None
    if snapshot is None or isinstance(snapshot, bool):
        restored = snapshot
    elif isinstance(snapshot, Mapping):
        restored_mapping = dict(snapshot)
        if not restored_mapping or set(restored_mapping) - {"enabled", "auto_start"}:
            raise ValueError("invalid runtime override snapshot")
        if any(not isinstance(value, bool) for value in restored_mapping.values()):
            raise ValueError("invalid runtime override snapshot")
        restored = restored_mapping
    else:  # pragma: no cover - guarded by the public type contract
        raise ValueError("invalid runtime override snapshot")

    with _cache_lock:
        if _is_mocked():
            current = _load_from_disk()
            if current.get(plugin_id) != expected_current:
                return False
            if current.get(plugin_id) == restored:
                return True
            candidate = dict(current)
            if restored is None:
                candidate.pop(plugin_id, None)
            else:
                candidate[plugin_id] = restored
            _save_to_disk(candidate)
            return True

        def _apply(draft: dict[str, Any]) -> bool:
            current = _extract_single_override(draft, plugin_id)
            if current != expected_current:
                return False
            if current == restored:
                return True
            if restored is None:
                _clear_plugin_override_in_draft(draft, plugin_id)
                return True
            entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
            if isinstance(restored, bool):
                entry["runtime"]["enabled"] = restored
                entry["runtime"]["auto_start"] = None
            else:
                enabled_val = restored.get("enabled")
                auto_start_val = restored.get("auto_start")
                entry["runtime"]["enabled"] = (
                    enabled_val if isinstance(enabled_val, bool) else None
                )
                entry["runtime"]["auto_start"] = (
                    auto_start_val if isinstance(auto_start_val, bool) else None
                )
            return True

        return bool(_mutate_host_state(_apply))


def reset_cache_for_testing() -> None:
    """Reset in-memory cache; intended for tests that swap the underlying store."""
    global _cache, _cache_write_blocked_by_invalid_content, _cache_store_key
    with _cache_lock:
        _cache = None
        _cache_write_blocked_by_invalid_content = False
        _cache_store_key = None
