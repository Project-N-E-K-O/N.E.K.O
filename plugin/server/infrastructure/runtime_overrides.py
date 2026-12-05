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
    global _cache_write_blocked_by_invalid_content, _cache_store_key
    store = get_host_state_store()
    try:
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
    _cache_write_blocked_by_invalid_content = False
    _cache_store_key = (store.path, int(snap.get("state_rev", 0)))
    return _extract_overrides_from_snapshot(snap)


_DEFAULT_LOAD_FROM_DISK = _load_from_disk


def _ensure_cache_can_be_written() -> None:
    if _cache_write_blocked_by_invalid_content:
        raise RuntimeOverrideWriteError(
            f"Refusing to overwrite {OVERRIDES_FILENAME} because it contains invalid content"
        )


def _save_to_disk(overrides: dict[str, RuntimeOverride]) -> None:
    global _cache_store_key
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
        _cache_store_key = (store.path, store.state_rev)
    except Exception as exc:
        logger.error(
            "Failed to persist plugin runtime overrides to {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideWriteError(
            f"Failed to persist plugin runtime overrides to {HOST_STATE_FILENAME}"
        ) from exc


def _cache_is_stale() -> bool:
    if _load_from_disk is not _DEFAULT_LOAD_FROM_DISK:
        return False
    if _cache is None or _cache_store_key is None:
        return True
    store = get_host_state_store()
    if store.corrupt_locked:
        return True
    return (store.path, store.state_rev) != _cache_store_key


def load_runtime_overrides() -> dict[str, RuntimeOverride]:
    """Return a snapshot of the persisted overrides; loads on first access."""
    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()
        return {
            plugin_id: dict(override) if isinstance(override, Mapping) else override
            for plugin_id, override in _cache.items()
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
    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()
        new_value: RuntimeOverride
        if auto_start is None:
            existing = _cache.get(plugin_id)
            if isinstance(existing, Mapping):
                new_value = dict(existing)
                new_value["enabled"] = enabled
            else:
                new_value = enabled
        else:
            new_value = {"enabled": enabled, "auto_start": auto_start}
        if _cache.get(plugin_id) == new_value:
            return
        candidate = dict(_cache)
        candidate[plugin_id] = new_value
        _ensure_cache_can_be_written()
        _save_to_disk(candidate)
        _cache = candidate


def set_runtime_auto_start_override(plugin_id: str, auto_start: bool) -> None:
    """Persist only the auto-start preference for ``plugin_id``."""
    if not plugin_id:
        return
    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()
        existing = _cache.get(plugin_id)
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
        candidate = dict(_cache)
        candidate[plugin_id] = new_value
        _ensure_cache_can_be_written()
        _save_to_disk(candidate)
        _cache = candidate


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

    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()

        existing = next(
            (
                _cache[plugin_id]
                for plugin_id in reversed(stale_ids)
                if plugin_id in _cache
            ),
            _cache.get(target_plugin_id),
        )
        if auto_start is None:
            if isinstance(existing, Mapping):
                new_value: RuntimeOverride = dict(existing)
                new_value["enabled"] = enabled
            else:
                new_value = enabled
        else:
            new_value = {"enabled": enabled, "auto_start": auto_start}

        candidate = dict(_cache)
        for plugin_id in stale_ids:
            candidate.pop(plugin_id, None)
        candidate[target_plugin_id] = new_value
        if candidate == _cache:
            return
        _ensure_cache_can_be_written()
        _save_to_disk(candidate)
        _cache = candidate


def clear_runtime_override(plugin_id: str) -> None:
    """Remove the override for ``plugin_id`` (e.g. when the plugin is deleted)."""
    if not plugin_id:
        return
    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()
        if plugin_id not in _cache:
            return
        candidate = dict(_cache)
        candidate.pop(plugin_id, None)
        _ensure_cache_can_be_written()
        _save_to_disk(candidate)
        _cache = candidate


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

    global _cache
    with _cache_lock:
        if _cache is None or _cache_is_stale():
            _cache = _load_from_disk()
        if _cache.get(plugin_id) != expected_current:
            return False
        if _cache.get(plugin_id) == restored:
            return True
        candidate = dict(_cache)
        if restored is None:
            candidate.pop(plugin_id, None)
        else:
            candidate[plugin_id] = restored
        _ensure_cache_can_be_written()
        _save_to_disk(candidate)
        _cache = candidate
        return True


def reset_cache_for_testing() -> None:
    """Reset in-memory cache; intended for tests that swap the underlying store."""
    global _cache, _cache_write_blocked_by_invalid_content, _cache_store_key
    with _cache_lock:
        _cache = None
        _cache_write_blocked_by_invalid_content = False
        _cache_store_key = None
