"""User-level persistence for per-plugin runtime toggles.

Backed by :class:`HostStateStore` (``plugin_host_state.json``) under
``plugins.<plugin_id>.runtime.{enabled, auto_start}``.

Conflicting copies use a source-specific key in place of the runtime ID.
Only entries the user actually toggled are stored as non-null fields; untouched
plugins inherit their manifest defaults. Legacy boolean representations remain
accepted by the public API and represent an ``enabled`` override only.

When ``HostStateStore`` enters ``corrupt_locked`` mode, read getters fall back
to ``None`` (manifest defaults) while writes fail closed with
:class:`RuntimeOverrideWriteError` without modifying the damaged file on disk.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

from plugin.logging_config import get_logger
from plugin.server.infrastructure.host_state_store import (
    HOST_STATE_FILENAME,
    HostStateStore,
    get_host_state_store,
    make_default_permissions_entry,
    make_default_plugin_entry,
    make_default_runtime_entry,
)
from utils.plugin_host_state import compute_exec_root_scope

logger = get_logger("server.infrastructure.runtime_overrides")

_cache_lock = threading.Lock()
RuntimeOverride = bool | dict[str, bool]


def runtime_override_key(declared_id: str, manifest: Path, *, conflicting: bool) -> str:
    """Bind a conflicting copy's toggles to its source, never its transient suffix.

    The catalog distinguishes actual conflicts from a user installation
    shadowing a builtin. A colon cannot occur in a plugin ID.
    Only the preferences use this key, never permissions or approval gates.
    """
    directory = manifest.parent
    # A managed upgrade replaces .g/<generation>/<id> within one
    # execution root. Flat and versioned installs there share an identity.
    if (directory.name == declared_id and directory.parent.parent.name == ".g"
            and re.fullmatch(r"[0-9a-f]{8}", directory.parent.name)):
        # The flat path may no longer exist and its ancestors may have no
        # letters to swap. Probe the installed directory for case folding.
        scope = compute_exec_root_scope(directory.parents[2] / declared_id, case_probe=directory)
    else:
        scope = compute_exec_root_scope(directory)
    scoped = f"{declared_id}:source:{scope}"
    # A unique install can have any directory name (e.g. my-plugin for
    # my_plugin). Keep its legacy / install-time settings. If a previous
    # conflict went away, keep the surviving copy's explicit preferences.
    # A read error cannot establish that a scoped preference is absent.
    # Unlike display getters, callers selecting a write target must know.
    if conflicting or scoped in load_runtime_overrides():
        return scoped
    return declared_id


class RuntimeOverridePersistenceError(OSError):
    """Base error for durable runtime-preference storage failures."""


class RuntimeOverrideReadError(RuntimeOverridePersistenceError):
    """The persisted runtime preferences could not be read safely."""


class RuntimeOverrideWriteError(RuntimeOverridePersistenceError):
    """Runtime preferences could not be committed to durable storage."""


def _store() -> HostStateStore:
    return get_host_state_store()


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


def _entry_is_empty(entry: Mapping[str, Any]) -> bool:
    return (
        entry.get("runtime") == make_default_runtime_entry()
        and entry.get("permissions") == make_default_permissions_entry()
    )


def clear_plugin_override_in_draft(draft: dict[str, Any], plugin_id: str) -> None:
    """Clear only explicit toggles in an existing host-state transaction."""
    plugins = draft["plugins"]
    entry = plugins.get(plugin_id)
    if not isinstance(entry, dict):
        return
    runtime = entry.get("runtime")
    if isinstance(runtime, dict):
        runtime["enabled"] = None
        runtime["auto_start"] = None
        runtime.pop("preference_source", None)
    if _entry_is_empty(entry):
        del plugins[plugin_id]


def registered_preference_source(plugin_id: str, store: HostStateStore) -> str | None:
    """Snapshot the owner of legacy toggles before entering the write transaction."""
    runtime = store.get_runtime_record(plugin_id)
    if runtime.get("preference_source") is not None or (
        runtime.get("enabled") is None and runtime.get("auto_start") is None
    ):
        return None

    from plugin.core.state import state

    try:
        with state.acquire_plugins_read_lock():
            meta = state.plugins.get(plugin_id)
            if not isinstance(meta, dict) or meta.get("runtime_override_key") != plugin_id:
                return None
            path = meta.get("config_path")
    except TimeoutError as exc:
        raise RuntimeOverrideReadError("Cannot establish runtime preference ownership") from exc
    if not isinstance(path, (str, Path)) or not path:
        return None
    return runtime_override_key(plugin_id, Path(path), conflicting=True)


def disable_installed_autostart_in_draft(
    draft: dict[str, Any], plugin_id: str, source: str | None, *, registered_source: str | None = None,
) -> None:
    """Turn off this installation's switch without touching the ID-based approval gate."""
    plugins = draft["plugins"]
    runtime = plugins.setdefault(plugin_id, make_default_plugin_entry())["runtime"]
    if source is not None:
        # Inspect the transaction's draft, not a second (possibly global)
        # store snapshot. Discovery prefers an existing scoped override.
        owner = runtime.get("preference_source")
        if owner is None and registered_source and _extract_single_override(draft, plugin_id) is not None:
            # Preserve the old registration's legacy toggles even if the
            # process restarts before discovery separates the copies.
            owner = runtime["preference_source"] = registered_source
        if owner not in (None, source) or _extract_single_override(draft, source) is not None:
            runtime = plugins.setdefault(source, make_default_plugin_entry())["runtime"]
        else:
            runtime["preference_source"] = source
    runtime["auto_start"] = False


def persist_first_install_autostart_off(plugin_id: str, manifest: Path | None) -> None:
    """Persist the initial switch for a CLI install outside the managed root."""
    source = runtime_override_key(plugin_id, manifest, conflicting=True) if manifest else None
    registered_source = registered_preference_source(plugin_id, _store())
    with _cache_lock:
        _mutate_host_state(lambda draft: disable_installed_autostart_in_draft(
            draft, plugin_id, source, registered_source=registered_source,
        ))


def _mutate_host_state(fn: Any) -> Any:
    try:
        return _store().mutate(fn, skip_if_unchanged=True)
    except Exception as exc:
        logger.error(
            "Failed to persist plugin runtime overrides to {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideWriteError(
            f"Failed to persist plugin runtime overrides to {HOST_STATE_FILENAME}"
        ) from exc


def _load_host_snapshot() -> dict[str, Any]:
    """Read the strict host snapshot under the caller's preference lock."""
    store = _store()
    try:
        store.refresh_if_changed()
        return store.snapshot()
    except Exception as exc:
        logger.error(
            "Failed to load plugin runtime overrides from {}: {}",
            HOST_STATE_FILENAME,
            exc,
        )
        raise RuntimeOverrideReadError(
            f"Failed to load plugin runtime overrides from {HOST_STATE_FILENAME}"
        ) from exc


def load_runtime_overrides() -> dict[str, RuntimeOverride]:
    """Return a fresh snapshot of the persisted overrides."""
    with _cache_lock:
        snap = _load_host_snapshot()
        result: dict[str, RuntimeOverride] = {}
        for plugin_id in snap.get("plugins") or {}:
            if isinstance(plugin_id, str):
                override = _extract_single_override(snap, plugin_id)
                if override is not None:
                    result[plugin_id] = override
        return result


def _get_runtime_override_entry(plugin_id: str) -> RuntimeOverride | None:
    if not plugin_id:
        return None
    try:
        return load_runtime_overrides().get(plugin_id)
    except RuntimeOverrideReadError as exc:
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


def _effective_runtime_switches(
    entry: RuntimeOverride | None, *, enabled: bool, auto_start: bool,
) -> tuple[bool, bool]:
    if isinstance(entry, bool):
        enabled = entry
    elif entry is not None:
        enabled = entry.get("enabled", enabled)
        auto_start = entry.get("auto_start", auto_start)
    return enabled, auto_start


def read_start_preferences(key: str, *, enabled: bool, auto_start: bool) -> tuple[bool, bool]:
    """Read both switches for a known key, propagating storage failures."""
    return _effective_runtime_switches(
        load_runtime_overrides().get(key), enabled=enabled, auto_start=auto_start,
    )


def resolve_runtime_preferences(
    declared_id: str, manifest: Path, *, conflicting: bool, enabled: bool, auto_start: bool,
) -> tuple[str, bool, bool]:
    """Choose the source and apply both toggles from one strict snapshot."""
    scoped = runtime_override_key(declared_id, manifest, conflicting=True)
    overrides = load_runtime_overrides()
    key = scoped if conflicting or scoped in overrides else declared_id
    enabled, auto_start = _effective_runtime_switches(
        overrides.get(key), enabled=enabled, auto_start=auto_start,
    )
    return key, enabled, auto_start


def recheck_start_preferences(
    declared_id: object, manifest: Path, *, enabled: bool, auto_start: bool, conflicting: bool = False,
) -> tuple[bool, bool]:
    """Retry an unreadable registration from one snapshot without granting write access."""
    if not isinstance(declared_id, str) or not declared_id:
        raise RuntimeOverrideReadError("Missing declared plugin ID")
    _, enabled, auto_start = resolve_runtime_preferences(
        declared_id, manifest, conflicting=conflicting, enabled=enabled, auto_start=auto_start,
    )
    return enabled, auto_start


def separate_conflicting_preferences(
    plugin_id: str, sources: set[str], *, registered_source: str | None,
) -> bool:
    """Move explicit settings once, only for the installation known to own them.

    Older records lack a source. Use the previously registered manifest if
    available, never the order of newly discovered duplicates. Approval and
    permissions belong to their original IDs and are deliberately left alone.
    Return whether an unassigned legacy preference remains for discovery
    to check against the effective copies.
    """
    with _cache_lock:
        snap = _load_host_snapshot()
        if _extract_single_override(snap, plugin_id) is None:
            return False
        owner = snap["plugins"][plugin_id]["runtime"].get("preference_source", registered_source)
        if not isinstance(owner, str) or owner not in sources:
            # Only discovery knows if a canonical copy still uses the bare
            # ID. An owner outside this group may also have been removed.
            return True

        def _apply(draft: dict[str, Any]) -> bool:
            if _extract_single_override(draft, plugin_id) is None:
                return False
            plugins = draft["plugins"]
            runtime = plugins[plugin_id]["runtime"]
            if runtime.get("preference_source", registered_source) != owner:
                return True
            target = plugins.setdefault(owner, make_default_plugin_entry())["runtime"]
            for field in ("enabled", "auto_start"):
                if target.get(field) is None:
                    target[field] = runtime.get(field)
            clear_plugin_override_in_draft(draft, plugin_id)
            return False

        return _mutate_host_state(_apply)


def set_runtime_override(
    plugin_id: str,
    enabled: bool,
    *,
    auto_start: bool | None = None,
    preference_source: str | None = None,
) -> None:
    """Persist user runtime preferences for ``plugin_id``."""
    if not plugin_id:
        return
    with _cache_lock:
        def _apply(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
            entry["runtime"]["enabled"] = enabled
            if preference_source is not None:
                entry["runtime"]["preference_source"] = preference_source
            if auto_start is not None:
                entry["runtime"]["auto_start"] = auto_start

        _mutate_host_state(_apply)


def set_runtime_auto_start_override(
    plugin_id: str, auto_start: bool, *, preference_source: str | None = None,
) -> None:
    """Persist only the auto-start preference for ``plugin_id``."""
    if not plugin_id:
        return
    with _cache_lock:
        def _apply(draft: dict[str, Any]) -> None:
            entry = draft["plugins"].setdefault(plugin_id, make_default_plugin_entry())
            entry["runtime"]["auto_start"] = auto_start
            if preference_source is not None:
                entry["runtime"]["preference_source"] = preference_source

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
                clear_plugin_override_in_draft(draft, plugin_id)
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
        def _apply(draft: dict[str, Any]) -> None:
            clear_plugin_override_in_draft(draft, plugin_id)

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
        def _apply(draft: dict[str, Any]) -> bool:
            current = _extract_single_override(draft, plugin_id)
            if current != expected_current:
                return False
            if current == restored:
                return True
            if restored is None:
                clear_plugin_override_in_draft(draft, plugin_id)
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
    with _cache_lock:
        _store().reset_cache()
